# Enphase Energy Graph for Tronbyt

Shows today's solar production, and consumption if your system meters it, as a graph on a 64x32 or 128x64 [Tronbyt](https://github.com/tronbyt/server) display.

![Mockup of the display with sample data](enphase_preview.png)

*Approximate mockup using made-up data.*

> **Status:** early. The tests use a fake Enphase API; check the numbers against Enlighten.

This is an unofficial project, not affiliated with or endorsed by Enphase Energy.

## How it works

| File | Purpose |
| --- | --- |
| `enphase_bridge.py` | Signs in to the Enphase API v4, renews tokens, caches data and serves it at `http://127.0.0.1:8765/today` |
| `enphase_energy.star` | Tronbyt app that reads from the bridge and draws the graph |
| `manifest.yaml` | App metadata for the Tronbyt server |

A separate bridge is used so that renewed OAuth tokens are saved to disk and survive restarts.

## Requirements

- A Tronbyt server running directly on the same machine as the bridge (for example, installed with Homebrew). A server in Docker cannot reach the bridge without changes.
- Python 3.8 or later. No third-party packages.
- An Enphase system and your Enlighten login.
- A free [Enphase developer account](https://developer-v4.enphase.com/) with an application on the Watt plan.
- macOS for the background service. `serve` is plain Python.

## Setup

1. Create an application at [developer-v4.enphase.com](https://developer-v4.enphase.com/) and note its API key, client ID and client secret.

2. Clone this repository and run the bridge:

   ```bash
   cd <repository-folder>
   python3 enphase_bridge.py
   ```

   The first run asks for your credentials. Open the printed link, approve access, and paste the code back into the terminal. The bridge then starts in the background, starts again at each login, and reports whether it is working.

3. In the Tronbyt web dashboard, add an app to your device and upload `enphase_energy.star`.

The background service runs from a copy in `~/.config/enphase-bridge`. After updating the script, run it again to replace that copy.

| Command | Action |
| --- | --- |
| `python3 enphase_bridge.py` | Sign in if needed, then (re)start the background service |
| `python3 enphase_bridge.py status` | Check the service |
| `python3 enphase_bridge.py auth` | Sign in again |
| `python3 enphase_bridge.py uninstall` | Stop and remove the service |
| `python3 enphase_bridge.py serve` | Run in the foreground |

## Reading the display

Each bar is half an hour, from midnight on the left. On a 128x64 display everything is drawn at twice the size, with a larger font.

| Element | Meaning |
| --- | --- |
| Blue, above the line | Solar production |
| Gray, above the line | Energy imported from the grid |
| Orange, below the line | Consumption |
| Gray, below the line | Energy exported to the grid |
| Numbers on the right | Today's production (top) and consumption (bottom), kWh |
| Bright dots on the line | 6am, noon and 6pm |
| Gray numbers | The cached data is not from today |
| Red dot | The latest fetch failed; older data is shown |

Import and export are calculated as the difference between consumption and production, so they do not account for a battery. Without a consumption meter, only production is drawn.

## API usage

The free Watt plan allows 10 requests per minute and 1,000 per month. To stay within it, the bridge:

- fetches only when the app asks for data;
- waits at least 75 minutes between attempts, including failed ones;
- fetches only between 05:00 and 22:00 local time, apart from the first fetch when it has no data.

This works out to about 900 requests per month. Enphase data can itself lag behind real time.

If there is no production meter, the bridge uses microinverter production data. If there is no consumption meter, only production is shown.

## Configuration

The app has one setting, **Bridge URL**, which defaults to `http://127.0.0.1:8765/today`.

The refresh interval and active hours are the `REFRESH`, `FIRST_HOUR` and `LAST_HOUR` constants in `enphase_bridge.py`. Shorter intervals can exceed the free quota. Run the script again after editing them.

When running `serve` by hand, these environment variables are also available:

| Variable | Default |
| --- | --- |
| `ENPHASE_PORT` | `8765` |
| `ENPHASE_DIR` | `~/.config/enphase-bridge` |
| `ENPHASE_API` | `https://api.enphaseenergy.com` (change only for testing) |

The background service uses the defaults.

## Security

- Your API key, client secret and tokens are stored **unencrypted** in `~/.config/enphase-bridge/config.json`, readable only by your user account. Never commit that file.
- The bridge listens only on `127.0.0.1`. It has no authentication, so do not expose it to a network.

## Troubleshooting

- **Log:** `~/.config/enphase-bridge/bridge.log` (when run as a service).
- **Sign-in errors:** run `python3 enphase_bridge.py auth` again. Refresh tokens expire after a month if not renewed.
- **Retry immediately:** delete `~/.config/enphase-bridge/cache.json`. The next request uses some of your quota.
- **App fails to render:** run `python3 enphase_bridge.py status`.

## Testing

The tests need only the standard library and never contact Enphase:

```bash
make test   # or: python3 -m unittest discover -s tests -v
```

The app tests run the Starlark file as Python with stand-in widgets, at both 64x32 and 128x64. GitHub Actions also runs the tests on Python 3.8 and 3.13, renders the app with real Pixlet at both sizes against the sample data in `tests/fixtures`, and attaches the rendered images to the run as the `renders` artifact.

To preview the larger layout locally, run `pixlet render -2 enphase_energy.star`.

## Releases

`make dist` builds `dist/enphase-energy-<version>.zip` with the app, manifest, bridge, README, license and preview image at the top level. The version comes from `git describe --tags`.

Pushing a tag that starts with `v` (for example `git tag v1.0.0 && git push origin v1.0.0`) runs the tests, then publishes a GitHub release with that zip attached.

## Uninstall

```bash
python3 enphase_bridge.py uninstall
rm -r ~/.config/enphase-bridge   # also removes your saved credentials
```
