#!/usr/bin/env python3
"""Drive the page in headless Chrome at desktop and mobile sizes and print measured results.

Usage: python3 scripts/browser-check.py URL [--out DIR]
Needs `pip install playwright` and a Chrome or Chromium install. Not part of CI.
Exits non-zero if any check fails.
"""

import argparse
import json
import sys
from pathlib import Path
from urllib.parse import urljoin
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

VIEWPORTS = {"desktop": (1440, 900), "mobile": (390, 844)}
EMPTY_PERMITS = "No validator permit changed between these blocks. 10 rows held a permit at each block."


def check_viewport(browser, url, name, size, out, recorded_bytes):
    width, height = size
    context = browser.new_context(viewport={"width": width, "height": height}, accept_downloads=True,
                                  device_scale_factor=2, has_touch=name == "mobile", is_mobile=name == "mobile")
    page = context.new_page()
    problems = {"console_errors": [], "page_errors": [], "failed_requests": [], "bad_responses": []}
    requests = []
    page.on("console", lambda msg: msg.type == "error" and problems["console_errors"].append(msg.text))
    page.on("pageerror", lambda err: problems["page_errors"].append(str(err)))
    page.on("requestfailed", lambda req: problems["failed_requests"].append(f"{req.url} {req.failure}"))
    page.on("response", lambda res: res.status >= 400 and problems["bad_responses"].append(f"{res.status} {res.url}"))
    page.on("request", lambda req: requests.append(req.url))

    page.goto(url, wait_until="load")
    first = page.evaluate("""() => ({
      headline: document.querySelector('#headline').textContent,
      subline: document.querySelector('#subline').textContent,
      blocks: document.querySelector('#blocks').innerText.replace(/\\s+/g, ' ').trim(),
      metrics: [...document.querySelectorAll('.metric')].map(m => m.textContent.replace(/\\s+/g, ' ').trim()),
      cells: document.querySelectorAll('#board .cell').length,
      changed: document.querySelectorAll('#board .cell.changed').length,
      rows: document.querySelectorAll('#rows tr.r').length,
      tabs: [...document.querySelectorAll('.tab')].map(t => t.textContent),
      legend: document.querySelector('.legend').textContent,
      fcp: (performance.getEntriesByName('first-contentful-paint')[0] || {}).startTime ?? null,
      scrollWidth: document.documentElement.scrollWidth,
      clientWidth: document.documentElement.clientWidth,
      fonts: [...document.fonts].filter(f => f.status === 'loaded').map(f => f.family + ' ' + f.weight),
      exportBox: (() => { const r = document.querySelector('#export').getBoundingClientRect(); return [r.left, r.top, r.width, r.height]; })(),
    })""")
    page.screenshot(path=str(out / f"{name}-first.png"))
    page.screenshot(path=str(out / f"{name}-full.png"), full_page=True)

    result = {"viewport": f"{width}x{height}", **first}
    result["document_requests"] = len(requests)

    # Board click on UID 58: row expands, umber connector to UID 153.
    page.click('#board .cell[data-uid="58"]')
    page.wait_for_timeout(250)
    result["select_58"] = page.evaluate("""() => ({
      cellSelected: document.querySelector('#board .cell[data-uid="58"]').getAttribute('aria-selected'),
      outline: getComputedStyle(document.querySelector('#board .cell[data-uid="58"]')).outlineColor,
      rowExpanded: document.querySelector('#rows tr.r[data-uid="58"]')?.getAttribute('aria-expanded'),
      detail: document.querySelector('#rows tr.detail')?.innerText.replace(/\\s+/g, ' ').trim(),
      connectors: [...document.querySelectorAll('#links line')].map(l => [l.dataset.from, l.dataset.to, l.getAttribute('stroke'), l.getAttribute('stroke-width')]),
      readout: document.querySelector('#readout').textContent,
    })""")
    page.screenshot(path=str(out / f"{name}-select-58.png"))

    # Row click selects the cell (bidirectional).
    page.click('#rows tr.r[data-uid="153"]')
    result["row_click_153"] = page.evaluate("""() => ({
      cellSelected: document.querySelector('#board .cell[data-uid="153"]').getAttribute('aria-selected'),
      connectors: [...document.querySelectorAll('#links line')].map(l => [l.dataset.from, l.dataset.to]),
    })""")

    # Keyboard: Escape clears, arrows move, Enter selects.
    page.focus('#board .cell[data-uid="153"]')
    page.keyboard.press("Escape")
    cleared = page.evaluate("() => document.querySelectorAll('#board .cell[aria-selected=true]').length")
    page.keyboard.press("ArrowRight")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    result["keyboard"] = {"cleared_selected": cleared, **page.evaluate("""() => ({
      focused: document.activeElement.dataset.uid,
      selected: [...document.querySelectorAll('#board .cell[aria-selected=true]')].map(c => c.dataset.uid),
    })""")}
    page.keyboard.press("Escape")

    page.click('.tab[data-filter="moved"]')
    result["filter_moved"] = page.evaluate("""() => ({
      rows: [...document.querySelectorAll('#rows tr.r')].map(r => Number(r.dataset.uid)),
      dimmed: document.querySelectorAll('#board .cell.dim').length,
      dimOpacity: getComputedStyle(document.querySelector('#board .cell.dim')).opacity,
    })""")
    page.click('.tab[data-filter="permits"]')
    result["filter_permits"] = page.evaluate("""() => ({
      rows: document.querySelectorAll('#rows tr.r').length,
      empty: document.querySelector('#empty').hidden ? null : document.querySelector('#empty').textContent,
    })""")
    page.click('.tab[data-filter="all"]')

    snapshot = """() => ({
      metrics: [...document.querySelectorAll('.metric')].map(m => m.textContent.replace(/\\s+/g, ' ').trim()),
      headline: document.querySelector('#headline').textContent,
      cells: [...document.querySelectorAll('#board .cell')].map(c => c.className + c.getAttribute('style')).join('|'),
      rows: document.querySelectorAll('#rows tr.r').length,
    })"""
    before_sim = page.evaluate(snapshot)
    page.check("#sim-toggle")
    after_sim = page.evaluate(snapshot)
    result["simulated"] = {
        "visible": page.is_visible("#sim"),
        "title": page.text_content("#sim-title"),
        "hatch": "repeating-linear-gradient" in page.evaluate("() => getComputedStyle(document.querySelector('#sim')).backgroundImage"),
        "facts": page.inner_text("#sim-facts").replace("\n", " | "),
        "real_data_unchanged": before_sim == after_sim,
    }
    page.locator("#sim").scroll_into_view_if_needed()
    page.wait_for_timeout(250)
    page.screenshot(path=str(out / f"{name}-simulated.png"))
    page.evaluate("() => window.scrollTo(0, 0)")

    with page.expect_download() as info:
        page.click("#export")
    download = info.value
    saved = out / f"{name}-{download.suggested_filename}"
    download.save_as(str(saved))
    body = saved.read_bytes()
    parsed = json.loads(body)
    result["export"] = {
        "filename": download.suggested_filename,
        "valid_json": True,
        "bytes": len(body),
        "identical_to_recorded_file": body == recorded_bytes,
        "counts": parsed["counts"],
    }
    result["overflow_after_interaction"] = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth")
    result.update({key: value for key, value in problems.items()})
    context.close()
    return result


def failures(r):
    expect = {
        "headline": "Between block #9,592,562 and #9,642,956, 58 of 256 UIDs on NetUID 1 changed hands. No validator permit changed.",
        "subline": "256 rows at each block, cross-checked against SubnetworkN · Captured 2026-12-03 17:58 UTC",
        "blocks": "#9,592,562 → #9,642,956",
        "metrics": ["55 joined", "55 left", "58 UIDs changed hands", "3 moved UID", "0 permit changes"],
        "cells": 256, "changed": 58, "rows": 58,
        "tabs": ["All 58", "Joined 55", "Left 55", "Moved 6", "Permits 0"],
        "legend": "Before ◤ / After ◢ · Joined · Left · Moved UID",
        "document_requests": 1,
    }
    bad = [f"{key}: {r[key]!r}" for key, value in expect.items() if r[key] != value]
    if r["scrollWidth"] > r["clientWidth"] or r["overflow_after_interaction"] > 0:
        bad.append("horizontal overflow")
    s = r["select_58"]
    if s["cellSelected"] != "true" or s["rowExpanded"] != "true" or s["connectors"] != [["58", "153", "#8A6D3B", "1"]]:
        bad.append(f"select 58: {s}")
    if r["row_click_153"] != {"cellSelected": "true", "connectors": [["58", "153"]]}:
        bad.append(f"row click 153: {r['row_click_153']}")
    if r["keyboard"] != {"cleared_selected": 0, "focused": "170", "selected": ["170"]}:
        bad.append(f"keyboard: {r['keyboard']}")
    if sorted(r["filter_moved"]["rows"]) != [58, 80, 89, 127, 153, 164]:
        bad.append(f"moved filter: {r['filter_moved']}")
    if r["filter_permits"] != {"rows": 0, "empty": EMPTY_PERMITS}:
        bad.append(f"permits filter: {r['filter_permits']}")
    sim = r["simulated"]
    if not (sim["visible"] and sim["hatch"] and sim["real_data_unchanged"] and sim["title"] == "Simulated scenario, not chain data"):
        bad.append(f"simulated: {sim}")
    if not r["export"]["identical_to_recorded_file"] or r["export"]["filename"] != "finney-netuid1-9592562-9642956.diff.json":
        bad.append(f"export: {r['export']}")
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
    report, problems = {}, {}
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception:
            browser = playwright.chromium.launch(headless=True)
        for name, size in VIEWPORTS.items():
            report[name] = check_viewport(browser, args.url, name, size, args.out, recorded)
            problems[name] = failures(report[name])
        browser.close()
    report["failures"] = problems
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if any(problems.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
