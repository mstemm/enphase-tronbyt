#!/usr/bin/env python3
"""Local bridge between the Enphase API v4 and the Tronbyt energy graph app.

  python3 enphase_bridge.py             sign in if needed, then run in the background
  python3 enphase_bridge.py status      check the background service
  python3 enphase_bridge.py auth        sign in again
  python3 enphase_bridge.py uninstall   stop the background service
  python3 enphase_bridge.py serve       run in the foreground

Uses only the standard library. Credentials stay in ~/.config/enphase-bridge,
and the server listens on 127.0.0.1 only. The background service is macOS only.
"""
import base64
import getpass
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

API = os.environ.get("ENPHASE_API", "https://api.enphaseenergy.com")
REDIRECT = "https://api.enphaseenergy.com/oauth/redirect_uri"
DIR = Path(os.environ.get("ENPHASE_DIR", Path.home() / ".config" / "enphase-bridge"))
CONFIG = DIR / "config.json"
CACHE = DIR / "cache.json"
LOG = DIR / "bridge.log"
LABEL = "local.enphase-bridge"
PLIST = Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"
PORT = int(os.environ.get("ENPHASE_PORT", "8765"))

# The free Watt plan allows 1,000 requests a month. Fetching at most every
# 75 minutes, 5am to 10pm, uses roughly 900.
REFRESH = 75 * 60
FIRST_HOUR, LAST_HOUR = 5, 22
BUCKETS = 48  # half-hour bars


def load(path):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}


def save(path, data):
    DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def request(url, headers, method="GET"):
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            return json.load(res)
    except urllib.error.HTTPError as e:
        e.detail = e.read().decode(errors="replace")[:300]  # Enphase's reason
        raise


def describe(error):
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code} {getattr(error, 'detail', '')}"
    return f"{type(error).__name__}: {error}"


def get_token(cfg, **params):
    basic = base64.b64encode(f"{cfg['client_id']}:{cfg['client_secret']}".encode()).decode()
    url = f"{API}/oauth/token?{urllib.parse.urlencode(params)}"
    tok = request(url, {"Authorization": f"Basic {basic}"}, "POST")
    cfg["access_token"] = tok["access_token"]
    cfg["refresh_token"] = tok["refresh_token"]  # rotates, so always store it
    cfg["expires_at"] = time.time() + int(tok.get("expires_in", 86400)) - 300
    save(CONFIG, cfg)


def refresh(cfg):
    get_token(cfg, grant_type="refresh_token", refresh_token=cfg["refresh_token"])


def api(cfg, path, **params):
    if time.time() >= cfg.get("expires_at", 0):
        refresh(cfg)
    params["key"] = cfg["api_key"]
    url = f"{API}{path}?{urllib.parse.urlencode(params)}"
    try:
        return request(url, {"Authorization": f"Bearer {cfg['access_token']}"})
    except urllib.error.HTTPError as e:
        if e.code != 401:
            raise
        refresh(cfg)
        return request(url, {"Authorization": f"Bearer {cfg['access_token']}"})


def telemetry(cfg, kind, day_start):
    path = f"/api/v4/systems/{cfg['system_id']}/telemetry/{kind}"
    return api(cfg, path, start_at=day_start, granularity="day").get("intervals", [])


def missing(error):
    """True if the error suggests this system has no such meter."""
    return 400 <= error.code < 500 and error.code not in (401, 429)


def bucket(intervals, day_start):
    """Sum 5- or 15-minute intervals into half-hour Wh values."""
    out, last = [0.0] * BUCKETS, -1
    for iv in intervals:
        i = int((iv["end_at"] - 1 - day_start) // 1800)
        if 0 <= i < BUCKETS:
            wh = iv.get("wh_del")
            out[i] += wh if wh is not None else iv.get("enwh") or 0
            last = max(last, i)
    return out[: last + 1]


def fetch(cfg, day_start):
    kind = cfg.get("production", "production_meter")
    try:
        prod = telemetry(cfg, kind, day_start)
    except urllib.error.HTTPError as e:
        if kind != "production_meter" or not missing(e):
            raise
        prod = telemetry(cfg, "production_micro", day_start)  # no production meter
        cfg["production"] = "production_micro"
        save(CONFIG, cfg)

    cons = None
    if cfg.get("consumption", True):
        try:
            cons = telemetry(cfg, "consumption_meter", day_start)
        except urllib.error.HTTPError as e:
            if not missing(e):
                raise
            cfg["consumption"] = False
            save(CONFIG, cfg)

    p = bucket(prod, day_start)
    c = None if cons is None else bucket(cons, day_start)
    return {
        "day_start": day_start,
        "prod": p,
        "cons": c,
        "prod_kwh": f"{sum(p) / 1000:.1f}",
        "cons_kwh": None if c is None else f"{sum(c) / 1000:.1f}",
    }


def today():
    now = time.time()
    t = time.localtime(now)
    day_start = int(time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 0, 0, 0, 0, 0, -1)))
    cache = load(CACHE)
    due = now - cache.get("last_attempt", 0) >= REFRESH
    awake = FIRST_HOUR <= t.tm_hour < LAST_HOUR
    if due and (awake or "prod" not in cache):
        cache["last_attempt"] = now  # failures count too, to protect the quota
        save(CACHE, cache)
        try:
            cache.update(fetch(load(CONFIG), day_start))
            cache["error"] = None
        except Exception as e:  # keep serving the last good data
            cache["error"] = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
            print(time.ctime(), "fetch failed:", describe(e), file=sys.stderr, flush=True)
        save(CACHE, cache)
    return dict(cache, old=cache.get("day_start") != day_start)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/today":
            self.send_error(404)
            return
        body = json.dumps(today()).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


def configured():
    return "system_id" in load(CONFIG)


def ask(label, saved=None, hidden=False):
    prompt = f"{label}{' (Enter keeps saved)' if saved else ''}: "
    value = (getpass.getpass(prompt) if hidden else input(prompt)).strip()
    return value or saved or ""


def auth():
    old = load(CONFIG)
    cfg = {
        "api_key": ask("API key, hidden", old.get("api_key"), hidden=True),
        "client_id": ask("Client ID", old.get("client_id")),
        "client_secret": ask("Client secret, hidden", old.get("client_secret"), hidden=True),
    }
    query = urllib.parse.urlencode(
        {"response_type": "code", "client_id": cfg["client_id"], "redirect_uri": REDIRECT})
    print(f"\nOpen this, sign in with your Enlighten account, and approve:\n\n{API}/oauth/authorize?{query}\n")
    code = ask("Paste the code (or the whole address) you get back")
    if "code=" in code:
        code = urllib.parse.parse_qs(urllib.parse.urlparse(code).query)["code"][0]
    try:
        get_token(cfg, grant_type="authorization_code", redirect_uri=REDIRECT, code=code)
        systems = api(cfg, "/api/v4/systems")["systems"]
    except urllib.error.HTTPError as e:
        sys.exit(f"\nEnphase refused: {describe(e)}\n"
                 "Check the API key and your app's Access Control boxes, then run this again.")
    if not systems:
        sys.exit("That Enlighten account has no systems.")
    for n, system in enumerate(systems):
        print(f"  {n}: {system.get('name')} ({system['system_id']})")
    pick = int(input("Which system? [0]: ") or 0) if len(systems) > 1 else 0
    cfg["system_id"] = systems[pick]["system_id"]
    save(CONFIG, cfg)
    CACHE.unlink(missing_ok=True)
    print("Signed in.")


def launchctl(*args):
    return subprocess.run(["launchctl", *args], capture_output=True, text=True)


def install():
    DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Run a private copy, so moving or deleting the download doesn't break it.
    script = DIR / "enphase_bridge.py"
    if Path(__file__).resolve() != script.resolve():
        shutil.copyfile(__file__, script)
    PLIST.parent.mkdir(parents=True, exist_ok=True)
    PLIST.write_bytes(plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [sys.executable, str(script), "serve"],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardErrorPath": str(LOG),
    }))
    domain = f"gui/{os.getuid()}"
    launchctl("bootout", f"{domain}/{LABEL}")  # replace any earlier copy
    for _ in range(5):  # unloading can take a moment
        result = launchctl("bootstrap", domain, str(PLIST))
        if result.returncode == 0:
            return
        time.sleep(1)
    sys.exit(f"launchd would not start it: {result.stderr.strip()}\n"
             "Make sure you are logged in on the Mac's desktop, then run this again.")


def status():
    local = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(10):
        try:
            with local.open(f"http://127.0.0.1:{PORT}/today", timeout=90) as res:
                data = json.load(res)
            break
        except (OSError, ValueError):
            time.sleep(1)
    else:
        sys.exit(f"Not responding. See {LOG}")
    if data.get("error"):
        print(f"Running, but the last fetch failed ({data['error']}). See {LOG}")
    else:
        print(f"Running. Production today: {data.get('prod_kwh', '?')} kWh")


def start():
    if not configured():
        auth()
    if load(CACHE).get("error"):
        CACHE.unlink(missing_ok=True)  # retry now instead of waiting
    install()
    status()


def uninstall():
    launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")
    PLIST.unlink(missing_ok=True)
    print(f"Stopped. Credentials are still in {DIR}")


def serve():
    if not configured():
        sys.exit("Not signed in. Run this script with no arguments first.")
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    commands = {"": start, "install": start, "auth": auth, "status": status,
                "uninstall": uninstall, "serve": serve}
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in commands:
        sys.exit(__doc__)
    commands[command]()
