#!/usr/bin/env python3
"""Drive the Stitch Forensic Explorer page in headless Chrome at desktop and mobile sizes.

Usage: python3 scripts/browser-check.py URL [--out DIR]
Needs `pip install playwright` and a Chrome or Chromium install. Not part of CI.
Exits non-zero if any check fails.
"""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
EMPTY_PERMITS = "No validator permit changed between these blocks. 10 rows held a permit at each block."


def check_viewport(browser, url, name, size, out, recorded_bytes, recorded_sha):
    width, height = size
    context = browser.new_context(
        viewport={"width": width, "height": height},
        accept_downloads=True,
        device_scale_factor=2,
        has_touch=name == "mobile",
        is_mobile=name == "mobile",
    )
    page = context.new_page()
    problems = {"console_errors": [], "page_errors": [], "failed_requests": [], "bad_responses": []}
    requests = []
    page.on("console", lambda msg: msg.type == "error" and problems["console_errors"].append(msg.text))
    page.on("pageerror", lambda err: problems["page_errors"].append(str(err)))
    page.on("requestfailed", lambda req: problems["failed_requests"].append(f"{req.url} {req.failure}"))
    page.on("response", lambda res: res.status >= 400 and problems["bad_responses"].append(f"{res.status} {res.url}"))
    page.on("request", lambda req: requests.append(req.url))

    page.goto(url, wait_until="load")
    page.wait_for_timeout(200)

    first = page.evaluate("""() => ({
      headline: document.querySelector('#headline').textContent.trim(),
      heroMeta: document.querySelector('#hero-meta').textContent.trim(),
      verifiedBadge: document.querySelector('#verified-badge-text').textContent.trim(),
      cells: document.querySelectorAll('#uid-matrix-grid .uid-cell').length,
      changedCells: document.querySelectorAll('#uid-matrix-grid .uid-cell:not(.status-unchanged)').length,
      defaultSelected: document.querySelector('#uid-matrix-grid .uid-cell[aria-selected="true"]')?.dataset.uid ?? null,
      defaultPartner: document.querySelector('#uid-matrix-grid .uid-cell.is-partner')?.dataset.uid ?? null,
      defaultConnector: [...document.querySelectorAll('#migration-links line[data-from]')].map(l => [l.dataset.from, l.dataset.to]),
      inspectorTitle: document.querySelector('#inspector-title').textContent.trim(),
      beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#inspector-after-hotkey').textContent.trim(),
      proofShaDigest: document.querySelector('#proof-sha-digest').textContent.trim(),
      proofShaStatus: document.querySelector('#proof-sha-status').textContent.trim(),
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
      fonts: [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family + ' ' + f.weight),
    })""")
    page.screenshot(path=str(out / f"live-stitch-{width}x{height}.png"))
    page.screenshot(path=str(out / f"{name}-full.png"), full_page=True)

    result = {"viewport": f"{width}x{height}", **first}
    result["document_requests"] = len(requests)

    # Test jump pill from UID 58 -> partner UID 153
    page.click("#inspector-jump-btn")
    page.wait_for_timeout(150)
    result["jump_153"] = page.evaluate("""() => ({
      selected: document.querySelector('#uid-matrix-grid .uid-cell[aria-selected="true"]')?.dataset.uid ?? null,
      partner: document.querySelector('#uid-matrix-grid .uid-cell.is-partner')?.dataset.uid ?? null,
      title: document.querySelector('#inspector-title').textContent.trim(),
      badge: document.querySelector('#inspector-badge').textContent.trim(),
      beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#inspector-after-hotkey').textContent.trim(),
    })""")

    # Test clicking unchanged UID 1 (must show real Finney hotkey from snapshots)
    page.click('#uid-matrix-grid .uid-cell[data-uid="1"]')
    result["select_unchanged_1"] = page.evaluate("""() => ({
      title: document.querySelector('#inspector-title').textContent.trim(),
      badge: document.querySelector('#inspector-badge').textContent.trim(),
      beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#inspector-after-hotkey').textContent.trim(),
    })""")

    # Test clicking changed UID 0
    page.click('#uid-matrix-grid .uid-cell[data-uid="0"]')
    result["select_changed_0"] = page.evaluate("""() => ({
      title: document.querySelector('#inspector-title').textContent.trim(),
      badge: document.querySelector('#inspector-badge').textContent.trim(),
      beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#inspector-after-hotkey').textContent.trim(),
    })""")

    # Test all 5 matrix filter pills
    filter_counts = {}
    for filt in ("all", "changed", "joined", "left", "moved"):
        page.click(f'#matrix-filters .filter-btn[data-filter="{filt}"]')
        filter_counts[filt] = page.evaluate(
            "() => document.querySelectorAll('#uid-matrix-grid .uid-cell:not(.is-dim)').length"
        )
    page.click('#matrix-filters .filter-btn[data-filter="all"]')
    result["matrix_filters"] = filter_counts

    # Test Verify SHA-256 Snapshot Proof accordion
    page.click("#proof-toggle-btn")
    result["proof_accordion"] = {
        "visible": page.is_visible("#proof-panel"),
        "before_hash": page.text_content("#proof-before-hash").strip(),
        "after_hash": page.text_content("#proof-after-hash").strip(),
        "sha_digest": page.text_content("#proof-sha-digest").strip(),
    }

    # Test Export Evidence JSON
    with page.expect_download() as info:
        page.click("#export")
    download = info.value
    saved = out / f"{name}-{download.suggested_filename}"
    download.save_as(str(saved))
    body = saved.read_bytes()
    result["export"] = {
        "filename": download.suggested_filename,
        "bytes": len(body),
        "identical_to_recorded_file": body == recorded_bytes,
    }

    # Test Churn Ledger tab
    page.click("#nav-ledger")
    page.wait_for_timeout(120)
    ledger_all = page.evaluate("() => document.querySelectorAll('#ledger-tbody tr.ledger-row').length")
    page.click('#ledger-filters .filter-btn[data-ledger-filter="permits"]')
    ledger_permits_empty = page.text_content("#ledger-empty").strip()
    page.click('#ledger-filters .filter-btn[data-ledger-filter="moved"]')
    ledger_moved = page.evaluate("() => [...document.querySelectorAll('#ledger-tbody tr.ledger-row')].map(r => Number(r.dataset.uid))")
    page.click('#ledger-filters .filter-btn[data-ledger-filter="all"]')
    ledger_overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    result["ledger"] = {
        "all_rows": ledger_all,
        "moved_rows": sorted(ledger_moved),
        "permits_empty": ledger_permits_empty,
        "overflow": ledger_overflow,
    }

    # Test Snapshot Integrity tab + isolated simulated scenario
    page.click("#nav-integrity")
    page.wait_for_timeout(120)
    before_kpis = page.evaluate("() => [...document.querySelectorAll('[data-metric]')].map(e => [e.dataset.metric, e.textContent])")
    page.check("#sim-toggle")
    after_kpis = page.evaluate("() => [...document.querySelectorAll('[data-metric]')].map(e => [e.dataset.metric, e.textContent])")
    integrity_overflow = page.evaluate("() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    result["integrity"] = {
        "sha_computed": page.text_content("#int-sha-computed").strip(),
        "sim_visible": page.is_visible("#sim"),
        "sim_title": page.text_content("#sim-title").strip(),
        "sim_hatch": "repeating-linear-gradient" in page.evaluate("() => getComputedStyle(document.querySelector('#sim')).backgroundImage"),
        "real_kpis_unchanged": before_kpis == after_kpis,
        "overflow": integrity_overflow,
    }

    # Return to Matrix tab and check final overflow
    page.click("#nav-matrix")
    result["overflow_after_interaction"] = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    result.update(problems)
    context.close()
    return result


def failures(r, recorded_sha):
    bad = []
    if r["headline"] != "58 Subnet UIDs Changed Hands Across 50,394 Blocks":
        bad.append(f"headline: {r['headline']!r}")
    if r["verifiedBadge"] != "256/256 Rows Verified":
        bad.append(f"verifiedBadge: {r['verifiedBadge']!r}")
    if r["cells"] != 256 or r["changedCells"] != 58:
        bad.append(f"cells: {r['cells']}/{r['changedCells']}")
    if r["defaultSelected"] != "58" or r["defaultPartner"] != "153" or r["defaultConnector"] != [["58", "153"]]:
        bad.append(f"default migration selection: {r['defaultSelected']}->{r['defaultPartner']} conn={r['defaultConnector']}")
    if r["beforeHotkey"] != "5DPhsT8oKLYskJrR8q82DJJPSQymuuJwDu6ihqQbboVF5sv4" or r["afterHotkey"] != "5HYz2rgi9JaZjfkd6qcYCQLe2UNccnQ6ivzRK4YjAtC8967f":
        bad.append(f"default hotkeys: {r['beforeHotkey']} / {r['afterHotkey']}")
    if r["proofShaDigest"] != recorded_sha or "Verified" not in r["proofShaStatus"]:
        bad.append(f"sha256: {r['proofShaDigest']} ({r['proofShaStatus']})")
    if r["jump_153"]["selected"] != "153" or r["jump_153"]["partner"] != "58":
        bad.append(f"jump_153: {r['jump_153']}")
    if r["select_unchanged_1"]["beforeHotkey"] != "5GWhsMskfnPseFhTgUHW2sMhLVsKf8yfTtYQBRs2JYf4Qyt3" or r["select_unchanged_1"]["afterHotkey"] != "5GWhsMskfnPseFhTgUHW2sMhLVsKf8yfTtYQBRs2JYf4Qyt3":
        bad.append(f"unchanged_1: {r['select_unchanged_1']}")
    if r["select_changed_0"]["beforeHotkey"] != "5DeZniUr9K6P3RxSdeggQDH52wcH77KNkWJn9sZ94Bxy5MRQ" or r["select_changed_0"]["afterHotkey"] != "5CXzzHm1PJaiqLLEucFiwCJwJ4Dp5z7pVQvHNPRwyYGxmBk1":
        bad.append(f"changed_0: {r['select_changed_0']}")
    if r["matrix_filters"] != {"all": 256, "changed": 58, "joined": 55, "left": 55, "moved": 6}:
        bad.append(f"matrix_filters: {r['matrix_filters']}")
    if not r["proof_accordion"]["visible"] or r["proof_accordion"]["sha_digest"] != recorded_sha:
        bad.append(f"proof_accordion: {r['proof_accordion']}")
    if not r["export"]["identical_to_recorded_file"] or r["export"]["filename"] != "finney-netuid1-9592562-9642956.diff.json":
        bad.append(f"export: {r['export']}")
    if r["ledger"]["all_rows"] != 58 or r["ledger"]["moved_rows"] != [58, 80, 89, 127, 153, 164] or r["ledger"]["permits_empty"] != EMPTY_PERMITS or r["ledger"]["overflow"] > 0:
        bad.append(f"ledger: {r['ledger']}")
    integ = r["integrity"]
    if not (integ["sim_visible"] and integ["sim_hatch"] and integ["real_kpis_unchanged"] and integ["sim_title"] == "Simulated scenario, not chain data" and integ["sha_computed"] == recorded_sha and integ["overflow"] <= 0):
        bad.append(f"integrity: {integ}")
    if r["scrollWidth"] > r["clientWidth"] or r["overflow_after_interaction"] > 0:
        bad.append(f"horizontal overflow: {r['scrollWidth']}/{r['clientWidth']} after={r['overflow_after_interaction']}")
    if r["document_requests"] != 1:
        bad.append(f"document_requests: {r['document_requests']}")
    for key in ("console_errors", "page_errors", "failed_requests", "bad_responses"):
        if r[key]:
            bad.append(f"{key}: {r[key]}")
    return bad


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url")
    parser.add_argument("--out", type=Path, default=Path("/tmp/ssd-pages-verify"))
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    recorded = urlopen(urljoin(args.url, "finney-subnet-1.diff.json"), timeout=20).read()
    recorded_sha = hashlib.sha256(recorded).hexdigest()
    report, problems = {}, {}
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = playwright.chromium.launch(headless=True)
        for name, size in VIEWPORTS.items():
            report[name] = check_viewport(browser, args.url, name, size, args.out, recorded, recorded_sha)
            problems[name] = failures(report[name], recorded_sha)
        browser.close()
    report["failures"] = problems
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if any(problems.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
