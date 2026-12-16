#!/usr/bin/env python3
"""Drive the Dark Stitch Forensic Matrix Explorer in headless Chrome at desktop and mobile sizes.

Usage: python3 scripts/browser-check.py URL [--out DIR]
Needs `pip install playwright` and a Chrome or Chromium install. Not part of CI.
Exits non-zero if any check fails.
"""

import argparse
import hashlib
import json
import sys
import tempfile
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
EMPTY_PERMITS = "No validator permit changed between these blocks. 10 rows held a permit at each block."
EXPECTED_MOVES = [["58", "153"], ["80", "164"], ["89", "127"]]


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
    page.wait_for_timeout(250)

    first = page.evaluate("""() => {
      function parseRgba(str) {
        const m = str.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)(?:,\\s*([0-9.]+))?/);
        return m ? [Number(m[1]), Number(m[2]), Number(m[3]), m[4] === undefined ? 1 : Number(m[4])] : [0, 0, 0, 1];
      }
      function compositeOver(fg, bg) {
        const a = fg[3];
        return [
          Math.round(fg[0] * a + bg[0] * (1 - a)),
          Math.round(fg[1] * a + bg[1] * (1 - a)),
          Math.round(fg[2] * a + bg[2] * (1 - a)),
        ];
      }
      function relLum([r, g, b]) {
        const toLin = (c) => {
          const s = c / 255;
          return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
        };
        return 0.2126 * toLin(r) + 0.7152 * toLin(g) + 0.0722 * toLin(b);
      }
      function contrast(fgStr, bgStr, underBgStr) {
        const under = underBgStr ? parseRgba(underBgStr) : [0, 0, 0, 1];
        const bgRgba = parseRgba(bgStr);
        const bgRgb = bgRgba[3] < 1 ? compositeOver(bgRgba, under) : bgRgba.slice(0, 3);
        const fgRgba = parseRgba(fgStr);
        const fgRgb = fgRgba[3] < 1 ? compositeOver(fgRgba, bgRgb) : fgRgba.slice(0, 3);
        const l1 = relLum(fgRgb);
        const l2 = relLum(bgRgb);
        const hi = Math.max(l1, l2);
        const lo = Math.min(l1, l2);
        return Number(((hi + 0.05) / (lo + 0.05)).toFixed(2));
      }

      const header = document.querySelector('#topbar');
      const topNavItems = {};
      for (const [key, sel] of [
        ['brand', '#brand-home'],
        ['nav_matrix', '#nav-matrix'],
        ['nav_ledger', '#nav-ledger'],
        ['nav_integrity', '#nav-integrity'],
        ['range_pill', '#block-range-pill'],
        ['verified_badge', '#verified-badge'],
      ]) {
        const el = document.querySelector(sel);
        const r = el.getBoundingClientRect();
        topNavItems[key] = {
          height: Number(r.height.toFixed(1)),
          width: Number(r.width.toFixed(1)),
          top: Number(r.top.toFixed(1)),
          whiteSpace: getComputedStyle(el).whiteSpace,
        };
      }

      const bodyCs = getComputedStyle(document.body);
      const cardCs = getComputedStyle(document.querySelector('#view-matrix .card'));
      const exportCs = getComputedStyle(document.querySelector('#export'));
      const metaCs = getComputedStyle(document.querySelector('#hero-meta'));
      const proofCs = getComputedStyle(document.querySelector('#proof-toggle-btn'));
      const proofHashCs = getComputedStyle(document.querySelector('#proof-sha-short'));
      const cellCs = getComputedStyle(document.querySelector('#uid-matrix-grid .uid-cell.status-unchanged'));

      const boardBox = document.querySelector('#board-wrap').getBoundingClientRect();
      const arcs = [...document.querySelectorAll('#migration-arcs path[data-from]')].map((p) => {
        const toCell = document.querySelector(`#uid-matrix-grid .uid-cell[data-uid="${p.dataset.to}"]`);
        const tr = toCell.getBoundingClientRect();
        const bLeft = tr.left - boardBox.left;
        const bRight = tr.right - boardBox.left;
        const bTop = tr.top - boardBox.top;
        const bBottom = tr.bottom - boardBox.top;
        const ex = Number(p.dataset.ex);
        const ey = Number(p.dataset.ey);
        const dxOut = Math.max(bLeft - ex, 0, ex - bRight);
        const dyOut = Math.max(bTop - ey, 0, ey - bBottom);
        const clearance = Number(Math.hypot(dxOut, dyOut).toFixed(2));
        return {
          from: p.dataset.from,
          to: p.dataset.to,
          primary: p.dataset.primary === 'true',
          d: p.getAttribute('d'),
          ex,
          ey,
          clearance,
        };
      });

      const ctaHeights = {
        export: Number(document.querySelector('#export').getBoundingClientRect().height.toFixed(1)),
        compare: Number(document.querySelector('#compare-toggle').getBoundingClientRect().height.toFixed(1)),
      };
      const filterChipHeights = Object.fromEntries(
        [...document.querySelectorAll('#matrix-filters .filter-btn')].map((b) => [
          b.dataset.filter,
          Number(b.getBoundingClientRect().height.toFixed(1)),
        ])
      );
      const teleReidx = document.querySelector('#tele-reindexed').getBoundingClientRect();
      const telePermits = document.querySelector('#tele-permits').getBoundingClientRect();
      const teleSepEl = document.querySelector('#tele-sep-line2');
      const teleSepCs = getComputedStyle(teleSepEl);
      const teleSepRect = teleSepEl.getBoundingClientRect();
      const teleGroup2Cs = getComputedStyle(document.querySelector('#tele-group-secondary'));
      const telemetryLine2 = {
        sepText: teleSepEl.textContent.trim(),
        sepDisplay: teleSepCs.display,
        sepWidth: Number(teleSepRect.width.toFixed(1)),
        columnGapPx: parseFloat(teleGroup2Cs.columnGap) || 0,
        horizontalGapPx: Number((telePermits.left - teleReidx.right).toFixed(1)),
        sameRow: Math.abs(teleReidx.top - telePermits.top) <= 4,
        sepBetween: teleSepRect.left >= teleReidx.right - 0.5 && teleSepRect.right <= telePermits.left + 0.5,
      };

      return {
        headline: document.querySelector('#headline').textContent.trim(),
        heroMeta: document.querySelector('#hero-meta').textContent.trim(),
        heroMetaTextTransform: metaCs.textTransform,
        verifiedBadge: document.querySelector('#verified-badge-text').textContent.trim(),
        cells: document.querySelectorAll('#uid-matrix-grid .uid-cell').length,
        changedCells: document.querySelectorAll('#uid-matrix-grid .uid-cell:not(.status-unchanged)').length,
        swappedCells: document.querySelectorAll('#uid-matrix-grid .uid-cell.status-changed').length,
        movedCells: document.querySelectorAll('#uid-matrix-grid .uid-cell.status-moved-out, #uid-matrix-grid .uid-cell.status-moved-in').length,
        defaultSelected: document.querySelector('#uid-matrix-grid .uid-cell[aria-selected="true"]')?.dataset.uid ?? null,
        defaultPartner: document.querySelector('#uid-matrix-grid .uid-cell.is-partner')?.dataset.uid ?? null,
        arcs,
        ctaHeights,
        filterChipHeights,
        telemetryLine2,
        inspectorTitle: document.querySelector('#inspector-title').textContent.trim(),
        beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
        afterHotkey: document.querySelector('#inspector-after-hotkey').textContent.trim(),
        permitSummary: document.querySelector('#inspector-permit-summary').textContent.trim(),
        proofShaDigest: document.querySelector('#proof-sha-digest').textContent.trim(),
        proofShaStatus: document.querySelector('#proof-sha-status').textContent.trim(),
        headerScrollHeight: header.scrollHeight,
        topNavItems,
        contrast: {
          bodyOnCanvas: contrast(bodyCs.color, bodyCs.backgroundColor),
          metaOnCanvas: contrast(metaCs.color, bodyCs.backgroundColor),
          textOnCard: contrast(bodyCs.color, cardCs.backgroundColor),
          exportCta: contrast(exportCs.color, exportCs.backgroundColor),
          proofOnCard: contrast(proofCs.color, proofCs.backgroundColor, cardCs.backgroundColor),
          proofHashOnSurface: contrast(proofHashCs.color, proofCs.backgroundColor, cardCs.backgroundColor),
          unchangedCell: contrast(cellCs.color, cellCs.backgroundColor),
        },
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        clientWidth: document.documentElement.clientWidth,
        fonts: [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family + ' ' + f.weight),
      };
    }""")

    page.screenshot(path=str(out / f"{name}-{width}x{height}-fold.png"), full_page=False)
    page.screenshot(path=str(out / f"{name}-{width}x{height}-full.png"), full_page=True)

    result = {"viewport": f"{width}x{height}", **first}
    result["document_requests"] = len(requests)

    # Test jump tag from UID 58 -> partner UID 153
    page.click("#inspector-before-jump")
    page.wait_for_timeout(150)
    result["jump_153"] = page.evaluate("""() => ({
      selected: document.querySelector('#uid-matrix-grid .uid-cell[aria-selected="true"]')?.dataset.uid ?? null,
      partner: document.querySelector('#uid-matrix-grid .uid-cell.is-partner')?.dataset.uid ?? null,
      title: document.querySelector('#inspector-title').textContent.trim(),
      badge: document.querySelector('#inspector-badge').textContent.trim(),
      beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#inspector-after-hotkey').textContent.trim(),
      primaryArc: [...document.querySelectorAll('#migration-arcs path[data-primary="true"]')].map(p => [p.dataset.from, p.dataset.to]),
    })""")

    # Test clicking UID 80 highlights 80 -> 164 arc & updates inspector
    page.click('#uid-matrix-grid .uid-cell[data-uid="80"]')
    page.wait_for_timeout(150)
    result["select_moved_80"] = page.evaluate("""() => ({
      selected: document.querySelector('#uid-matrix-grid .uid-cell[aria-selected="true"]')?.dataset.uid ?? null,
      partner: document.querySelector('#uid-matrix-grid .uid-cell.is-partner')?.dataset.uid ?? null,
      title: document.querySelector('#inspector-title').textContent.trim(),
      beforeHotkey: document.querySelector('#inspector-before-hotkey').textContent.trim(),
      primaryArc: [...document.querySelectorAll('#migration-arcs path[data-primary="true"]')].map(p => [p.dataset.from, p.dataset.to]),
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

    # Test SHA-256 Snapshot Proof accordion
    page.click("#proof-toggle-btn")
    result["proof_accordion"] = {
        "visible": page.is_visible("#proof-panel"),
        "before_hash": page.text_content("#proof-before-hash").strip(),
        "after_hash": page.text_content("#proof-after-hash").strip(),
        "sha_digest": page.text_content("#proof-sha-digest").strip(),
        "sha_status": page.text_content("#proof-sha-status").strip(),
    }

    # Test Export Evidence JSON
    with page.expect_download() as info:
        page.click("#export")
    download = info.value
    with tempfile.TemporaryDirectory() as tmpdir:
        saved = Path(tmpdir) / download.suggested_filename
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
    ledger_overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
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
    integrity_overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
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
        "() => document.documentElement.scrollWidth - window.innerWidth"
    )
    result.update(problems)
    context.close()
    return result


def failures(name, r, recorded_sha):
    bad = []
    if r["headline"] != "58 Subnet UIDs Changed Hands Across 50,394 Blocks":
        bad.append(f"headline: {r['headline']!r}")
    if r["heroMeta"] != "Finney Mainnet · NetUID 1 · SubnetworkN=256 Verified" or r["heroMetaTextTransform"] != "none":
        bad.append(f"heroMeta: {r['heroMeta']!r} (textTransform={r['heroMetaTextTransform']!r})")
    if r["verifiedBadge"] != "256/256 Rows Verified":
        bad.append(f"verifiedBadge: {r['verifiedBadge']!r}")
    if r["cells"] != 256 or r["changedCells"] != 58 or r["swappedCells"] != 52 or r["movedCells"] != 6:
        bad.append(f"cells: total={r['cells']} changed={r['changedCells']} swapped={r['swappedCells']} moved={r['movedCells']}")
    if r["defaultSelected"] != "58" or r["defaultPartner"] != "153":
        bad.append(f"default migration selection: {r['defaultSelected']}->{r['defaultPartner']}")
    arc_pairs = [[a["from"], a["to"]] for a in r["arcs"]]
    primary_arcs = [[a["from"], a["to"]] for a in r["arcs"] if a["primary"]]
    if sorted(arc_pairs) != sorted(EXPECTED_MOVES) or primary_arcs != [["58", "153"]]:
        bad.append(f"arcs: pairs={arc_pairs} primary={primary_arcs}")
    for a in r["arcs"]:
        if a["clearance"] < 1.5:
            bad.append(f"arc {a['from']}->{a['to']} endpoint overlaps destination tile: clearance={a['clearance']}px")
    if r["beforeHotkey"] != "5DPhsT8oKLYskJrR8q82DJJPSQymuuJwDu6ihqQbboVF5sv4" or r["afterHotkey"] != "5HYz2rgi9JaZjfkd6qcYCQLe2UNccnQ6ivzRK4YjAtC8967f":
        bad.append(f"default hotkeys: {r['beforeHotkey']} / {r['afterHotkey']}")
    if r["proofShaDigest"] != recorded_sha or "Verified" not in r["proofShaStatus"]:
        bad.append(f"sha256: {r['proofShaDigest']} ({r['proofShaStatus']})")
    if r["jump_153"]["selected"] != "153" or r["jump_153"]["partner"] != "58" or r["jump_153"]["primaryArc"] != [["58", "153"]]:
        bad.append(f"jump_153: {r['jump_153']}")
    if r["select_moved_80"]["selected"] != "80" or r["select_moved_80"]["partner"] != "164" or r["select_moved_80"]["primaryArc"] != [["80", "164"]]:
        bad.append(f"select_moved_80: {r['select_moved_80']}")
    if r["select_unchanged_1"]["beforeHotkey"] != "5GWhsMskfnPseFhTgUHW2sMhLVsKf8yfTtYQBRs2JYf4Qyt3" or r["select_unchanged_1"]["afterHotkey"] != "5GWhsMskfnPseFhTgUHW2sMhLVsKf8yfTtYQBRs2JYf4Qyt3":
        bad.append(f"unchanged_1: {r['select_unchanged_1']}")
    if r["select_changed_0"]["beforeHotkey"] != "5DeZniUr9K6P3RxSdeggQDH52wcH77KNkWJn9sZ94Bxy5MRQ" or r["select_changed_0"]["afterHotkey"] != "5CXzzHm1PJaiqLLEucFiwCJwJ4Dp5z7pVQvHNPRwyYGxmBk1":
        bad.append(f"changed_0: {r['select_changed_0']}")
    if r["matrix_filters"] != {"all": 256, "changed": 58, "joined": 55, "left": 55, "moved": 6}:
        bad.append(f"matrix_filters: {r['matrix_filters']}")
    if not r["proof_accordion"]["visible"] or r["proof_accordion"]["sha_digest"] != recorded_sha or "Verified" not in r["proof_accordion"]["sha_status"]:
        bad.append(f"proof_accordion: {r['proof_accordion']}")
    if not r["export"]["identical_to_recorded_file"] or r["export"]["filename"] != "finney-netuid1-9592562-9642956.diff.json":
        bad.append(f"export: {r['export']}")
    if r["ledger"]["all_rows"] != 58 or r["ledger"]["moved_rows"] != [58, 80, 89, 127, 153, 164] or r["ledger"]["permits_empty"] != EMPTY_PERMITS or r["ledger"]["overflow"] > 0:
        bad.append(f"ledger: {r['ledger']}")
    integ = r["integrity"]
    if not (integ["sim_visible"] and integ["sim_hatch"] and integ["real_kpis_unchanged"] and integ["sim_title"] == "Simulated scenario, not chain data" and integ["sha_computed"] == recorded_sha and integ["overflow"] <= 0):
        bad.append(f"integrity: {integ}")
    if r["scrollWidth"] != r["innerWidth"] or r["overflow_after_interaction"] > 0:
        bad.append(f"horizontal overflow: scrollWidth={r['scrollWidth']} innerWidth={r['innerWidth']} after={r['overflow_after_interaction']}")
    if name == "desktop":
        if r["headerScrollHeight"] > 58:
            bad.append(f"headerScrollHeight={r['headerScrollHeight']} (>58)")
        for item_key in ("brand", "nav_matrix", "nav_ledger", "nav_integrity", "range_pill", "verified_badge"):
            h = r["topNavItems"][item_key]["height"]
            ws = r["topNavItems"][item_key]["whiteSpace"]
            if h > 38:
                bad.append(f"desktop topbar {item_key} height={h} (>38)")
            if ws != "nowrap":
                bad.append(f"desktop topbar {item_key} whiteSpace={ws}")
    if name == "mobile":
        for cta_key, h in r["ctaHeights"].items():
            if h < 48.0:
                bad.append(f"mobile CTA {cta_key} height={h} (<48)")
        for chip_key, h in r["filterChipHeights"].items():
            if h < 36.0:
                bad.append(f"mobile filter chip {chip_key} height={h} (<36)")
        tl2 = r["telemetryLine2"]
        if not (tl2["sepDisplay"] != "none" and tl2["sepText"] == "·" and tl2["sepWidth"] > 0 and tl2["columnGapPx"] >= 12 and tl2["sameRow"] and tl2["sepBetween"]):
            bad.append(f"mobile telemetry line 2 spacing/separator: {tl2}")
    c = r["contrast"]
    if c["bodyOnCanvas"] < 7.0 or c["exportCta"] < 6.5 or c["textOnCard"] < 7.0 or c["proofHashOnSurface"] < 7.0:
        bad.append(f"contrast below target: {c}")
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
            problems[name] = failures(name, report[name], recorded_sha)
        browser.close()
    report["failures"] = problems
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if any(problems.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
