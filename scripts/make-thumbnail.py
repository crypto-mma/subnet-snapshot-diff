#!/usr/bin/env python3
"""Compose the 1280x720 thumbnail: title type set in IBM Plex over the 2K concept plate.

Usage: python3 scripts/make-thumbnail.py PLATE.png OUT.png [OUT.png ...]
Needs Pillow and playwright. The plate is an illustration with no data in it;
all figures live in the real page.
"""

import argparse
import base64
import io
import sys
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
WIDTH, HEIGHT = 1280, 720
# Left edge of the metal plate in the 1280x720 frame, measured on the plate: (x, y) points.
PLATE_EDGE = [(595, 134), (392, 512)]
CLEARANCE = 32


def data_uri(path, media_type):
    return f"data:{media_type};base64," + base64.b64encode(path.read_bytes()).decode()


def page_html(plate_uri):
    sans = data_uri(ROOT / "fonts" / "IBMPlexSans-Var-latin.woff2", "font/woff2")
    mono = data_uri(ROOT / "fonts" / "IBMPlexMono-Regular-latin.woff2", "font/woff2")
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
@font-face {{ font-family: Plex; font-weight: 400 600; src: url({sans}) format("woff2"); }}
@font-face {{ font-family: PlexMono; font-weight: 400; src: url({mono}) format("woff2"); }}
html, body {{ margin: 0; width: {WIDTH}px; height: {HEIGHT}px; overflow: hidden; }}
body {{ background: url({plate_uri}) 0 0 / {WIDTH}px {HEIGHT}px no-repeat; -webkit-font-smoothing: antialiased; }}
.block {{ position: absolute; left: 72px; top: 178px; }}
h1 {{ margin: 0; font: 600 62px/64px Plex; letter-spacing: -0.02em; color: #141619; }}
.rule {{ width: 56px; height: 4px; background: #C2621A; margin: 30px 0 22px; }}
p {{ margin: 0; font: 400 21px/30px Plex; color: #5A5E66; }}
.mono {{ margin-top: 12px; font: 400 16px/24px PlexMono; color: #141619; }}
</style></head><body><div class="block" id="block">
<h1>Subnet<br>Snapshot<br>Diff</h1>
<div class="rule"></div>
<p>Deterministic Finney<br>UID Forensics</p>
<p class="mono">16x16 State Diff · NetUID 1</p>
</div></body></html>"""


def edge_x(y):
    (x1, y1), (x2, y2) = PLATE_EDGE
    return x1 + (x2 - x1) * (y - y1) / (y2 - y1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plate", type=Path)
    parser.add_argument("out", type=Path, nargs="+")
    args = parser.parse_args()

    plate = Image.open(args.plate).convert("RGB")
    if abs(plate.width / plate.height - WIDTH / HEIGHT) > 0.01:
        sys.exit(f"plate must be 16:9, got {plate.width}x{plate.height}")
    buffer = io.BytesIO()
    plate.resize((WIDTH, HEIGHT), Image.LANCZOS).save(buffer, "PNG")
    plate_uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()

    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = playwright.chromium.launch(headless=True)
        page = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT}, device_scale_factor=1)
        page.set_content(page_html(plate_uri))
        page.evaluate("document.fonts.ready")
        loaded = page.evaluate("[...document.fonts].every(f => f.status === 'loaded')")
        lines = page.evaluate("""() => [...document.querySelectorAll('h1, p, .rule')].flatMap(node => {
          const range = document.createRange(); range.selectNodeContents(node);
          const rects = node.classList.contains('rule') ? [node.getBoundingClientRect()] : [...range.getClientRects()];
          return rects.map(r => [r.left, r.top, r.right, r.bottom]);
        })""")
        png = page.screenshot(type="png")
        browser.close()

    if not loaded:
        sys.exit("fonts did not load")
    tightest = min(edge_x(bottom) - right for _left, _top, right, bottom in lines)
    if tightest < CLEARANCE:
        sys.exit(f"type comes within {tightest:.0f}px of the plate")
    image = Image.open(io.BytesIO(png))
    assert image.size == (WIDTH, HEIGHT), image.size
    for out in args.out:
        out.parent.mkdir(parents=True, exist_ok=True)
        image.save(out, "PNG", optimize=True)
        print(f"wrote {out.name} {image.width}x{image.height}")
    print(f"closest type to plate edge: {tightest:.0f}px")
    return 0


if __name__ == "__main__":
    sys.exit(main())
