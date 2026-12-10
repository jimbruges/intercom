#!/usr/bin/env python3
"""Wi-Fi QR code as flush-embossed geometry for the INTERCOM top panel (v7).

Same approach as humdrum: the top panel has a 38 x 38 x 0.8 mm recess and the
dark modules rise from its floor to sit flush with the panel's outer face, so
they can be coloured in with a marker. The panel prints outer face down.

Credentials: tools/wifi.local.env if it exists, else the demo tools/wifi.env.
Output: enclosure/wall-v7/qr_emboss.json (demo) or enclosure/wall-v7/local/.

    pip install segno
    python3 tools/qr_emboss.py           # your own credentials if present
    python3 tools/qr_emboss.py --demo    # demo credentials
"""
import json, sys
from pathlib import Path
import segno

ROOT = Path(__file__).resolve().parent.parent
DEMO_ENV, LOCAL_ENV = ROOT / "tools" / "wifi.env", ROOT / "tools" / "wifi.local.env"
# world coordinates on the top panel (must match intercom-v7-signage-gen.py)
CENTER = (-44.0, -26.5)
FLOOR_Z, TOP_Z = 120.2, 121.0   # recess floor, panel face
CODE_MM = 33.0
INSET = 0.06  # keeps neighbouring rectangles from sharing faces


def read_env(p):
    env = {}
    for line in p.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1); env[k.strip()] = v.strip()
    return env


def esc(s):
    for ch in '\;,:"':
        s = s.replace(ch, "\\" + ch)
    return s


def merge_rects(m):
    open_runs, rects = {}, []
    for y, row in enumerate(m + [[False] * len(m[0])]):
        runs, x = set(), 0
        while x < len(row):
            if row[x]:
                x0 = x
                while x < len(row) and row[x]:
                    x += 1
                runs.add((x0, x - x0))
            x += 1
        for key in list(open_runs):
            if key in runs:
                open_runs[key][1] += 1; runs.discard(key)
            else:
                y0, h = open_runs.pop(key); rects.append((key[0], y0, key[1], h))
        for key in runs:
            open_runs[key] = [y, 1]
    return rects


def main():
    local = LOCAL_ENV.exists() and "--demo" not in sys.argv
    env = read_env(LOCAL_ENV if local else DEMO_ENV)
    qr = segno.make(f"WIFI:T:WPA;S:{esc(env['SSID'])};P:{esc(env['PASSWORD'])};;", error="m")
    m = [[bool(v) for v in row] for row in qr.matrix]
    n = len(m); s = CODE_MM / n
    x0, ytop = CENTER[0] - CODE_MM / 2, CENTER[1] + CODE_MM / 2  # +y = toward the wall = top of the code
    boxes = [[round(x0 + x * s + INSET, 4), round(ytop - (y + h) * s + INSET, 4),
              round(x0 + (x + w) * s - INSET, 4), round(ytop - y * s - INSET, 4)] for x, y, w, h in merge_rects(m)]
    out = ROOT / "enclosure" / "wall-v7" / ("local" if local else "")
    out.mkdir(parents=True, exist_ok=True)
    (out / "qr_emboss.json").write_text(json.dumps({"ssid": env["SSID"], "version": qr.version, "error": qr.error,
        "modules": n, "module_mm": round(s, 4), "floor_z": FLOOR_Z, "top_z": TOP_Z, "rects_xyxy": boxes}, indent=1))
    print(f"QR v{qr.version}-{qr.error}: {n}x{n} modules of {s:.2f} mm, {len(boxes)} rectangles -> {out.relative_to(ROOT)}/")


if __name__ == "__main__":
    main()
