#!/usr/bin/env python3
"""Inline the recorded evidence, 256-slot snapshots, SHA-256 digests, and fonts into index.html.

The page must paint the real Finney diff and all 256 real UIDs at first render
with no request and no backend, and open cleanly from file:// too, so data and
fonts live inside the HTML. Run after changing the recorded diff, the fixture,
or the fonts. `--check` exits non-zero when index.html is stale.
"""

import argparse
import base64
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import serve  # noqa: E402

PAGE = ROOT / "index.html"
DIFF = ROOT / "finney-subnet-1.diff.json"
SNAPSHOTS = ROOT / "finney-subnet-1.snapshots.json"
FONTS = [
    ("IBM Plex Sans", "400 600", "IBMPlexSans-Var-latin.woff2"),
    ("IBM Plex Mono", "400", "IBMPlexMono-Regular-latin.woff2"),
    ("IBM Plex Mono", "500", "IBMPlexMono-Medium-latin.woff2"),
]
LATIN = ("U+0000-00FF, U+0131, U+0152-0153, U+02BB-02BC, U+02C6, U+02DA, U+02DC, U+0304, U+0308, "
         "U+0329, U+2000-206F, U+20AC, U+2122, U+2191, U+2193, U+2212, U+2215, U+FEFF, U+FFFD")
EVIDENCE = re.compile(r"<!-- evidence:start -->.*?<!-- evidence:end -->", re.S)
FONT_BLOCK = re.compile(r"/\* fonts:start \*/.*?/\* fonts:end \*/", re.S)


def script_json(element_id, data):
    text = json.dumps(data, separators=(",", ":"), ensure_ascii=False).replace("</", "<\\/")
    return f'<script type="application/json" id="{element_id}">{text}</script>'


def compact_snapshots(pair, diff_bytes, snap_bytes):
    return {
        "network": pair["network"],
        "netuid": pair["netuid"],
        "before_height": pair["before"]["height"],
        "before_hash": pair["before"]["hash"],
        "after_height": pair["after"]["height"],
        "after_hash": pair["after"]["hash"],
        "diff_sha256": hashlib.sha256(diff_bytes).hexdigest(),
        "snapshots_sha256": hashlib.sha256(snap_bytes).hexdigest(),
        "before": [[row["hotkey"], row["validator_permit"]] for row in pair["before"]["rows"]],
        "after": [[row["hotkey"], row["validator_permit"]] for row in pair["after"]["rows"]],
    }


def font_faces():
    rules = []
    for family, weight, name in FONTS:
        data = base64.b64encode((ROOT / "fonts" / name).read_bytes()).decode()
        rules.append(
            f'@font-face {{ font-family: "{family}"; font-style: normal; font-weight: {weight}; '
            f'font-display: swap; src: url(data:font/woff2;base64,{data}) format("woff2"); '
            f"unicode-range: {LATIN}; }}"
        )
    return "\n".join(rules)


def build(page_text):
    diff_bytes = DIFF.read_bytes()
    snap_bytes = SNAPSHOTS.read_bytes()
    recorded = json.loads(diff_bytes.decode("utf-8"))
    pair = json.loads(snap_bytes.decode("utf-8"))
    simulated = serve.recorded_example(simulate=True)
    slots = compact_snapshots(pair, diff_bytes, snap_bytes)
    evidence = "\n".join([
        "<!-- evidence:start -->",
        script_json("evidence", recorded),
        script_json("simulated-evidence", simulated),
        script_json("snapshot-slots", slots),
        "<!-- evidence:end -->",
    ])
    fonts = "/* fonts:start */\n" + font_faces() + "\n/* fonts:end */"
    text = EVIDENCE.sub(lambda _: evidence, page_text, count=1)
    return FONT_BLOCK.sub(lambda _: fonts, text, count=1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if index.html is out of date")
    args = parser.parse_args()
    current = PAGE.read_text(encoding="utf-8")
    fresh = build(current)
    if args.check:
        if fresh != current:
            print("index.html is stale: run python3 scripts/build-page.py", file=sys.stderr)
            return 1
        print("index.html embeds the current evidence, snapshots, and fonts")
        return 0
    PAGE.write_text(fresh, encoding="utf-8")
    print("index.html updated")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
