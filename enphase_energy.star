"""
Applet: Energy Graph
Summary: Today's solar energy graph
Description: Graphs today's Enphase production and consumption via enphase_bridge.py.
Author: me
"""

load("http.star", "http")
load("render.star", "canvas", "render")
load("schema.star", "schema")

DEFAULT_URL = "http://127.0.0.1:8765/today"
PROD_COLOR = "#3ae"
CONS_COLOR = "#e70"
GRID_COLOR = "#444"  # imported (above the line) or exported (below it)
AXIS_COLOR = "#222"
TICK_COLOR = "#777"  # 6am, noon and 6pm
OLD_COLOR = "#666"

BARS = 48  # one per half hour

# The layout is drawn for 64x32 and scaled up whole on larger displays.
FONTS = {1: "tom-thumb", 2: "6x13"}

def layout():
    """Returns the layout for this display: 1 for 64x32, 2 for 128x64."""
    s = max(1, min(canvas.width() // 64, canvas.height() // 32, 2))
    return struct(
        scale = s,
        width = 64 * s,
        height = 32 * s,
        half = (32 * s - s) // 2,  # pixels above and below the center line
        font = FONTS[s],
    )

def message(text, size):
    return render.Root(
        child = render.Box(
            child = render.WrappedText(content = text, font = size.font, color = "#fa0", align = "center"),
        ),
    )

def scale(value, top, half):
    # Any nonzero value gets at least one pixel.
    if value <= 0:
        return 0
    return max(1, int(value * half / top + 0.5))

def column(i, prod, cons, metered, top, size):
    p = prod[i] if i < len(prod) else 0
    c = cons[i] if i < len(cons) else 0
    made = scale(p, top, size.half)
    used = scale(c, top, size.half)

    # Both halves reach the same height: solar + import == use + export.
    total = max(made, used) if metered and i < len(cons) else made
    segments = [
        (size.half - total, "#000"),
        (total - made, GRID_COLOR),
        (made, PROD_COLOR),
        (size.scale, TICK_COLOR if i in (12, 24, 36) else AXIS_COLOR),
        (used, CONS_COLOR),
        (total - used if metered else 0, GRID_COLOR),
    ]

    # Zero-height boxes are skipped: Pixlet would stretch them to fill.
    return render.Column(
        children = [render.Box(width = size.scale, height = h, color = color) for h, color in segments if h > 0],
    )

def label(kwh, color, size):
    if len(kwh) > 4:
        kwh = kwh.split(".")[0]  # only 4 characters fit
    return render.Text(kwh, font = size.font, color = color)

def main(config):
    size = layout()
    rep = http.get(config.get("url") or DEFAULT_URL, ttl_seconds = 300)
    if rep.status_code != 200:
        return message("Bridge error %d" % rep.status_code, size)

    data = rep.json()
    if data.get("prod") == None:
        return message("Enphase: %s" % (data.get("error") or "no data"), size)

    prod = data["prod"]
    metered = data.get("cons") != None
    cons = data.get("cons") or []
    top = float(max(prod + cons + [1]))
    old = data.get("old")

    totals = [label(data["prod_kwh"], OLD_COLOR if old else PROD_COLOR, size)]
    totals.append(render.Text("kWh", font = size.font, color = OLD_COLOR))
    if metered:
        totals.append(label(data["cons_kwh"], OLD_COLOR if old else CONS_COLOR, size))

    screen = render.Row(
        children = [
            render.Row(children = [column(i, prod, cons, metered, top, size) for i in range(BARS)]),
            render.Box(
                width = size.width - BARS * size.scale,
                height = size.height,
                child = render.Column(
                    expanded = True,
                    main_align = "space_around",
                    cross_align = "center",
                    children = totals,
                ),
            ),
        ],
    )

    # A red dot in the corner means the latest fetch failed.
    if data.get("error"):
        screen = render.Stack(
            children = [
                screen,
                render.Padding(
                    pad = (size.width - size.scale, 0, 0, 0),
                    child = render.Box(width = size.scale, height = size.scale, color = "#f00"),
                ),
            ],
        )

    return render.Root(child = screen)

def get_schema():
    return schema.Schema(
        version = "1",
        fields = [
            schema.Text(
                id = "url",
                name = "Bridge URL",
                desc = "Address of enphase_bridge.py",
                icon = "link",
                default = DEFAULT_URL,
            ),
        ],
    )
