#!/usr/bin/env python3
"""Check that the repository is ready to submit.

Runs the hygiene lint, validates submission.yaml, confirms every required artifact
exists, and verifies that the Finney figures agree across the recorded diff, the
recorded snapshots, index.html, README.md, and submission.yaml.

--local accepts demo_video values of pending_youtube_upload. Without it a public
or unlisted YouTube URL is required.
"""

import argparse
import json
import re
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from snapshot_diff import FIXTURE, compare, headline, subline  # noqa: E402

PENDING = "pending_youtube_upload"
REPOSITORY = "https://github.com/crypto-mma/subnet-snapshot-diff"
PAGES = "https://crypto-mma.github.io/subnet-snapshot-diff/"
YOUTUBE = re.compile(r"https://(www\.)?(youtube\.com/watch\?v=|youtu\.be/|youtube\.com/shorts/)[A-Za-z0-9_-]{11}([?&][\w=&-]*)?")


def parse_yaml(text):
    """Read the plain subset submission.yaml uses: mappings, scalar lists, scalars."""
    lines = []
    for raw in text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if "\t" in raw[: len(raw) - len(raw.lstrip())]:
            raise ValueError(f"tab indentation: {raw!r}")
        lines.append((len(raw) - len(raw.lstrip(" ")), stripped))
    if not lines:
        raise ValueError("empty document")
    value, index = _block(lines, 0, lines[0][0])
    if index != len(lines):
        raise ValueError(f"unexpected indentation at {lines[index][1]!r}")
    return value


def _block(lines, index, indent):
    if lines[index][1].startswith("- "):
        items = []
        while index < len(lines) and lines[index][0] == indent and lines[index][1].startswith("- "):
            items.append(_scalar(lines[index][1][2:].strip()))
            index += 1
        return items, index
    mapping = {}
    while index < len(lines) and lines[index][0] == indent:
        key, colon, rest = lines[index][1].partition(":")
        if not colon or not key.strip() or key.strip() in mapping:
            raise ValueError(f"bad or duplicate key line {lines[index][1]!r}")
        index += 1
        if rest.strip():
            mapping[key.strip()] = _scalar(rest.strip())
        elif index < len(lines) and lines[index][0] > indent:
            mapping[key.strip()], index = _block(lines, index, lines[index][0])
        else:
            mapping[key.strip()] = None
    return mapping, index


def _scalar(text):
    if text.startswith('"'):
        return json.loads(text)
    if text.startswith("'") and text.endswith("'"):
        return text[1:-1].replace("''", "'")
    if text in ("true", "false"):
        return text == "true"
    if text in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def png_size(path):
    header = path.read_bytes()[:24]
    if header[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return struct.unpack(">II", header[16:24])


def embedded(page, element_id):
    match = re.search(rf'<script type="application/json" id="{element_id}">(.*?)</script>', page, re.S)
    return json.loads(match.group(1)) if match else None


class Checks:
    def __init__(self):
        self.failures = []

    def expect(self, condition, label):
        print(("ok    " if condition else "FAIL  ") + label)
        if not condition:
            self.failures.append(label)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--local", action="store_true", help=f"accept demo_video {PENDING}")
    parser.add_argument("--submission", type=Path, default=ROOT / "submission.yaml", help=argparse.SUPPRESS)
    args = parser.parse_args()
    check = Checks()

    lint = subprocess.run([sys.executable, str(ROOT / "scripts" / "lint-hygiene.py")],
                          capture_output=True, text=True, check=False)
    check.expect(lint.returncode == 0, "lint-hygiene: " + (lint.stdout.strip().splitlines() or ["no output"])[-1])
    if lint.returncode:
        print(lint.stdout + lint.stderr)

    try:
        meta = parse_yaml(args.submission.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        check.expect(False, f"submission.yaml parses ({error})")
        return 1
    check.expect(isinstance(meta, dict), "submission.yaml is a mapping")
    check.expect(meta.get("event") == "Bittensor Global Hackathon 2026", "event is Bittensor Global Hackathon 2026")
    check.expect(meta.get("checkpoint") == 2 and str(meta.get("track", "")).startswith("Track 2"), "Track 2, Checkpoint 2")
    check.expect(meta.get("project") == "Subnet Snapshot Diff", "project name")
    check.expect(meta.get("publisher") == "crypto-mma", "publisher is crypto-mma")
    check.expect(meta.get("license") == "MIT" and (ROOT / "LICENSE").is_file()
                 and "MIT License" in (ROOT / "LICENSE").read_text(encoding="utf-8"), "MIT LICENSE present")
    check.expect((meta.get("repository") or {}).get("url") == REPOSITORY, f"repository url is {REPOSITORY}")
    check.expect((meta.get("live_demo") or {}).get("url") == PAGES, f"live demo url is {PAGES}")

    video = meta.get("demo_video") or {}
    url, status = video.get("url"), video.get("status")
    if args.local and url == PENDING and status == PENDING:
        check.expect(True, f"demo_video is {PENDING} (accepted with --local)")
    else:
        check.expect(isinstance(url, str) and bool(YOUTUBE.fullmatch(url)), f"demo_video.url is a YouTube URL ({url})")
        check.expect(status in ("public", "unlisted"), f"demo_video.status is public or unlisted ({status})")

    artifacts = meta.get("artifacts") or []
    missing = [name for name in artifacts if not (ROOT / name).is_file()]
    check.expect(len(artifacts) >= 10 and not missing, f"{len(artifacts)} required artifacts exist" + (f", missing {missing}" if missing else ""))
    thumbnail = ROOT / str(meta.get("thumbnail"))
    check.expect(thumbnail.is_file() and png_size(thumbnail) == (1280, 720), "thumbnail is a 1280x720 PNG")

    diff = json.loads((ROOT / "finney-subnet-1.diff.json").read_text(encoding="utf-8"))
    replayed = compare(json.loads(FIXTURE.read_text(encoding="utf-8")), "offline")
    check.expect({**replayed, "mode": diff["mode"]} == diff, "recorded snapshots replay to the recorded diff")

    m = meta.get("measurements") or {}
    counts, before, after = diff["counts"], diff["before"], diff["after"]
    moves = [f"{x['before_uid']} -> {x['after_uid']}" for x in diff["changes"]["hotkey_uid_moves"]]
    expected = {
        "network": diff["network"], "netuid": diff["netuid"], "endpoint": diff["endpoint"],
        "captured_at_utc": diff["captured_at_utc"],
        "before_block": before["height"], "before_hash": before["hash"],
        "after_block": after["height"], "after_hash": after["hash"],
        "rows_per_block": before["rows"] if before["rows"] == after["rows"] else None,
        "member_count_source": before["membership_evidence"]["source"],
        "storage_cross_checked": before["storage_cross_checked"] and after["storage_cross_checked"],
        "hotkeys_joined": counts["hotkeys_added"], "hotkeys_left": counts["hotkeys_removed"],
        "uids_changed_hands": counts["uid_replacements"], "hotkeys_moved_uid": counts["hotkey_uid_moves"],
        "moved_uids": moves, "validator_permit_changes": counts["validator_permit_changes"],
        "permits_true_each_block": before["permits_true"] if before["permits_true"] == after["permits_true"] else None,
        "permits_false_each_block": before["permits_false"] if before["permits_false"] == after["permits_false"] else None,
        "unknown_permits": counts["unknown_validator_permits"],
    }
    wrong = {key: (m.get(key), value) for key, value in expected.items() if m.get(key) != value}
    check.expect(not wrong, "submission.yaml measurements match the recorded diff" + (f" {wrong}" if wrong else ""))

    page = (ROOT / "index.html").read_text(encoding="utf-8")
    check.expect(embedded(page, "evidence") == diff, "index.html embeds the recorded diff unchanged")
    slots = embedded(page, "snapshot-slots") or {}
    snap_pair = json.loads(FIXTURE.read_text(encoding="utf-8"))
    slots_ok = (
        slots.get("before") == [[r["hotkey"], r["validator_permit"]] for r in snap_pair["before"]["rows"]]
        and slots.get("after") == [[r["hotkey"], r["validator_permit"]] for r in snap_pair["after"]["rows"]]
    )
    check.expect(slots_ok, "index.html embeds all 256 real snapshot slots unchanged")
    headline_match = re.search(r'<h1 id="headline">(.*?)</h1>', page, re.S)
    headline_text = re.sub(r"<[^>]+>", "", headline_match.group(1)).strip() if headline_match else ""
    expected_headline = f"{counts['uid_replacements']} of {before['rows']} UIDs changed hands."
    check.expect(headline_text == expected_headline, "index.html static headline matches the diff")
    check.expect(f"#{before['height']:,}" in page and f"#{after['height']:,}" in page, "index.html carries both block heights")
    check.expect(
        f"{before['rows']} rows at each block" in page and "matching SubnetworkN" in page,
        "index.html carries SubnetworkN row verification copy",
    )
    static_metrics = dict(re.findall(r'data-metric="([a-z_]+)">(\d+)<', page))
    expected_metrics = {
        "uid_replacements": str(counts["uid_replacements"]),
        "rows": str(before["rows"]),
        "hotkeys_added": str(counts["hotkeys_added"]),
        "hotkeys_removed": str(counts["hotkeys_removed"]),
        "hotkey_uid_moves": str(counts["hotkey_uid_moves"]),
        "validator_permit_changes": str(counts["validator_permit_changes"]),
    }
    check.expect(static_metrics == expected_metrics, f"index.html static KPI counts match {expected_metrics}")

    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    needles = [headline(diff), before["hash"], after["hash"], PAGES, "docs/thumbnail-1280x720.png",
               f"{before['permits_true']} / {before['permits_false']} / {before['permits_unknown']}"]
    needles += [f"UID {x['before_uid']} → {x['after_uid']}" for x in diff["changes"]["hotkey_uid_moves"]]
    absent = [needle for needle in needles if needle not in readme]
    check.expect(not absent, "README.md states the recorded figures" + (f", missing {absent}" if absent else ""))

    print(f"submit-check ({'local' if args.local else 'strict'}): {len(check.failures)} failures")
    return 1 if check.failures else 0


if __name__ == "__main__":
    sys.exit(main())
