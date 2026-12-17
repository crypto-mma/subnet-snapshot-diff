#!/usr/bin/env python3
"""Drive the Clear Ledger v4 UI in headless Chrome at desktop and mobile sizes.

Usage: python3 scripts/browser-check.py URL [--out DIR] [--prefix NAME]
Needs `pip install playwright` and a Chrome or Chromium install. Not part of CI.
Exits non-zero if any check fails.
"""

import argparse
import copy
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


def measure_board_arcs(page, container_selector):
    return page.evaluate("""(sel) => {
      const svg = document.querySelector(`${sel} svg.board`);
      if (!svg) return [];
      const svgRect = svg.getBoundingClientRect();
      const vb = svg.viewBox.baseVal;
      const scaleX = svgRect.width / vb.width;
      const scaleY = svgRect.height / vb.height;
      return [...svg.querySelectorAll('g.arc-layer')].map((g) => {
        const toUid = g.dataset.to;
        const cell = svg.querySelector(`g.c[data-uid="${toUid}"]`);
        const clipRectEl = cell.querySelector('clipPath rect') || cell.querySelector('rect');
        const visualEl = cell.querySelector('g[clip-path]') || cell.querySelector('rect');
        const cellRect = visualEl.getBoundingClientRect();
        const textEl = cell.querySelector('text') || svg.querySelector(`text[data-uid="${toUid}"]`);
        const textRect = textEl ? textEl.getBoundingClientRect() : null;
        const poly = g.querySelector('polygon');
        const polyRect = poly.getBoundingClientRect();

        const tipSvgX = Number(g.dataset.tipX);
        const tipSvgY = Number(g.dataset.tipY);
        const tipPxX = svgRect.left + tipSvgX * scaleX;
        const tipPxY = svgRect.top + tipSvgY * scaleY;

        const dxOutPx = Math.max(cellRect.left - tipPxX, 0, tipPxX - cellRect.right);
        const dyOutPx = Math.max(cellRect.top - tipPxY, 0, tipPxY - cellRect.bottom);
        const tipClearancePx = Number(Math.hypot(dxOutPx, dyOutPx).toFixed(2));

        const rx = Number(clipRectEl.getAttribute('x'));
        const ry = Number(clipRectEl.getAttribute('y'));
        const rw = Number(clipRectEl.getAttribute('width'));
        const rh = Number(clipRectEl.getAttribute('height'));
        const dxOutSvg = Math.max(rx - tipSvgX, 0, tipSvgX - (rx + rw));
        const dyOutSvg = Math.max(ry - tipSvgY, 0, tipSvgY - (ry + rh));
        const tipClearanceSvg = Number(Math.hypot(dxOutSvg, dyOutSvg).toFixed(2));

        const overlapsCell = !(
          polyRect.right <= cellRect.left + 0.25
          || polyRect.left >= cellRect.right - 0.25
          || polyRect.bottom <= cellRect.top + 0.25
          || polyRect.top >= cellRect.bottom - 0.25
        );
        const overlapsLabel = textRect ? !(
          polyRect.right <= textRect.left
          || polyRect.left >= textRect.right
          || polyRect.bottom <= textRect.top
          || polyRect.top >= textRect.bottom
        ) : false;

        return {
          from: g.dataset.from,
          to: toUid,
          primary: g.dataset.primary === 'true',
          tipClearanceSvg,
          tipClearancePx,
          overlapsCell,
          overlapsLabel,
        };
      });
    }""", container_selector)


def make_synthetic_diff(recorded):
    alt = copy.deepcopy(recorded)
    alt["before"]["height"] = 9500000
    alt["after"]["height"] = 9501000
    alt["changes"]["uid_replacements"] = alt["changes"]["uid_replacements"][:4]
    alt["changes"]["hotkeys_added"] = alt["changes"]["hotkeys_added"][:3]
    alt["changes"]["hotkeys_removed"] = alt["changes"]["hotkeys_removed"][:3]
    alt["changes"]["hotkey_uid_moves"] = alt["changes"]["hotkey_uid_moves"][:1]
    alt["counts"]["uid_replacements"] = len(alt["changes"]["uid_replacements"])
    alt["counts"]["hotkeys_added"] = len(alt["changes"]["hotkeys_added"])
    alt["counts"]["hotkeys_removed"] = len(alt["changes"]["hotkeys_removed"])
    alt["counts"]["hotkey_uid_moves"] = len(alt["changes"]["hotkey_uid_moves"])
    return alt


def check_viewport(browser, url, name, size, out, recorded_bytes, recorded_sha, prefix):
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
      function relLum([r, g, b]) {
        const toLin = (c) => {
          const s = c / 255;
          return s <= 0.03928 ? s / 12.92 : Math.pow((s + 0.055) / 1.055, 2.4);
        };
        return 0.2126 * toLin(r) + 0.7152 * toLin(g) + 0.0722 * toLin(b);
      }
      function contrast(fgStr, bgStr) {
        const l1 = relLum(parseRgba(fgStr).slice(0, 3));
        const l2 = relLum(parseRgba(bgStr).slice(0, 3));
        return Number(((Math.max(l1, l2) + 0.05) / (Math.min(l1, l2) + 0.05)).toFixed(2));
      }

      const bodyCs = getComputedStyle(document.body);
      const cardCs = getComputedStyle(document.querySelector('.herob'));
      const ctaEl = window.innerWidth <= 760 ? document.querySelector('#export-mobile') : document.querySelector('#export');
      const ctaCs = getComputedStyle(ctaEl);
      const subCs = getComputedStyle(document.querySelector('#hero-sub'));

      const primaryControls = [];
      for (const el of document.querySelectorAll('header a, header button, main a, main button, .mbar button')) {
        if (el.closest('[hidden]') || el.closest('.sheet')) continue;
        const cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden') continue;
        const r = el.getBoundingClientRect();
        if (r.width === 0 || r.height === 0) continue;
        primaryControls.push({
          id: el.id || el.className,
          text: el.textContent.trim().slice(0, 32),
          height: Number(r.height.toFixed(1)),
        });
      }

      const mbarEl = document.querySelector('.mbar');
      const mbarBefore = mbarEl ? getComputedStyle(mbarEl, '::before') : null;

      return {
        headline: document.querySelector('#headline').textContent.trim(),
        netChip: document.querySelector('#net-chip').textContent.trim(),
        heroRange: document.querySelector('#hero-range-blocks').textContent.trim(),
        heroCells: document.querySelectorAll('#hero-board-well svg.board g.c').length,
        heroChangedCells: document.querySelectorAll('#hero-board-well svg.board g.c[data-changed="true"]').length,
        previewRows: document.querySelectorAll('#preview-ledger .lrow').length,
        cardProofStatus: document.querySelector('#card-proof-status').textContent.trim(),
        cardProofShort: document.querySelector('#card-proof-short').textContent.trim(),
        primaryControls,
        minControlHeight: Math.min(...primaryControls.map((c) => c.height)),
        mobileFade: mbarBefore ? {
          height: mbarBefore.height,
          pointerEvents: mbarBefore.pointerEvents,
          backgroundImage: mbarBefore.backgroundImage,
        } : null,
        contrast: {
          bodyOnCanvas: contrast(bodyCs.color, bodyCs.backgroundColor),
          subOnCard: contrast(subCs.color, cardCs.backgroundColor),
          textOnCard: contrast(bodyCs.color, cardCs.backgroundColor),
          exportCta: contrast(ctaCs.color, ctaCs.backgroundColor),
        },
        scrollWidth: document.documentElement.scrollWidth,
        innerWidth: window.innerWidth,
        fonts: [...document.fonts].filter((f) => f.status === 'loaded').map((f) => f.family + ' ' + f.weight),
      };
    }""")

    hero_arcs = measure_board_arcs(page, "#hero-board-well")
    page.screenshot(path=str(out / f"{prefix}{name}-{width}x{height}.png"), full_page=False)
    page.screenshot(path=str(out / f"{prefix}{name}-full.png"), full_page=True)

    result = {"viewport": f"{width}x{height}", **first, "hero_arcs": hero_arcs, "document_requests": len(requests)}

    # 1. Open drawer on Board tab via hero selected strip
    page.click("#hero-selrow")
    page.wait_for_timeout(250)
    drawer_board_overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    drawer_arcs = measure_board_arcs(page, "#drawer-board-well")
    drawer_board_meta = page.evaluate("""() => {
      const svg = document.querySelector('#drawer-board-well svg.board');
      const children = svg ? [...svg.children] : [];
      const lastArcIdx = children.reduce((acc, el, i) => (el.classList.contains('arc-layer') ? i : acc), -1);
      const labelsIdx = children.findIndex((el) => el.classList.contains('board-labels'));
      const movedLabel = document.querySelector('#board-filters button[data-board-filter="moved"]')?.textContent.trim() ?? '';
      return {
        movedChipLabel: movedLabel,
        labelsAboveArcs: lastArcIdx >= 0 && labelsIdx > lastArcIdx,
      };
    }""")
    if name == "desktop":
        page.screenshot(path=str(out / f"{prefix}drawer-board-desktop-1440x900.png"), full_page=False)

    # Check Board tab filters
    board_filters = {}
    for filt in ("all", "joined", "left", "moved"):
        page.click(f'#board-filters button[data-board-filter="{filt}"]')
        board_filters[filt] = page.evaluate(
            '() => document.querySelectorAll(\'#drawer-board-well g.c[data-changed="true"]:not(.is-dim)\').length'
        )
    page.click('#board-filters button[data-board-filter="all"]')

    # Check default UID 58 inspector & Copy button
    default_inspector = page.evaluate("""() => ({
      title: document.querySelector('#insp-title').textContent.trim(),
      beforeHotkey: document.querySelector('#insp-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#insp-after-hotkey').textContent.trim(),
      facts: document.querySelector('#insp-facts').textContent.trim(),
    })""")
    page.click("#copy-before-btn")
    page.wait_for_timeout(100)
    copy_hotkey_feedback = page.evaluate("() => document.querySelector('#copy-before-btn').classList.contains('copied')")

    # Click move partner link -> UID 153
    page.click('#insp-facts [data-jump-uid="153"]')
    jump_153 = page.evaluate("""() => ({
      title: document.querySelector('#insp-title').textContent.trim(),
      beforeHotkey: document.querySelector('#insp-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#insp-after-hotkey').textContent.trim(),
      selected: document.querySelector('#drawer-board-well g.c[aria-selected="true"]')?.dataset.uid ?? null,
    })""")

    # Click UID 80 -> primary arc shifts to 80->164
    page.click('#drawer-board-well g.c[data-uid="80"]')
    select_80 = page.evaluate("""() => ({
      title: document.querySelector('#insp-title').textContent.trim(),
      beforeHotkey: document.querySelector('#insp-before-hotkey').textContent.trim(),
      primaryArcs: [...document.querySelectorAll('#drawer-board-well g.arc-layer[data-primary="true"]')].map(g => [g.dataset.from, g.dataset.to]),
    })""")

    # Click unchanged UID 1 and changed UID 0
    page.click('#drawer-board-well g.c[data-uid="1"]')
    select_1 = page.evaluate("""() => ({
      title: document.querySelector('#insp-title').textContent.trim(),
      beforeHotkey: document.querySelector('#insp-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#insp-after-hotkey').textContent.trim(),
    })""")

    page.click('#drawer-board-well g.c[data-uid="0"]')
    select_0 = page.evaluate("""() => ({
      title: document.querySelector('#insp-title').textContent.trim(),
      beforeHotkey: document.querySelector('#insp-before-hotkey').textContent.trim(),
      afterHotkey: document.querySelector('#insp-after-hotkey').textContent.trim(),
    })""")

    # Keyboard navigation on Board SVG: focus UID 0, ArrowRight -> UID 1, Enter -> selects UID 1
    page.focus('#drawer-board-well g.c[data-uid="0"]')
    page.keyboard.press("ArrowRight")
    page.keyboard.press("Enter")
    kb_selected = page.evaluate("() => document.querySelector('#insp-title').textContent.trim()")

    # Restore UID 58
    page.click('#drawer-board-well g.c[data-uid="58"]')

    result["drawer_board"] = {
        "overflow": drawer_board_overflow,
        "arcs": drawer_arcs,
        "moved_chip_label": drawer_board_meta["movedChipLabel"],
        "labels_above_arcs": drawer_board_meta["labelsAboveArcs"],
        "filters": board_filters,
        "default_inspector": default_inspector,
        "copy_feedback": copy_hotkey_feedback,
        "jump_153": jump_153,
        "select_80": select_80,
        "select_1": select_1,
        "select_0": select_0,
        "kb_selected": kb_selected,
    }

    # 2. Switch to Changes tab
    page.click("#tab-changes")
    page.wait_for_timeout(150)
    changes_overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    changes_meta = page.evaluate("""() => {
      const movedChipLabel = document.querySelector('#changes-filters button[data-changes-filter="moved"]')?.textContent.trim() ?? '';
      const wrappedRows = [...document.querySelectorAll('#drawer-ledger .lrow .lstory')]
        .filter((el) => {
          const lh = parseFloat(getComputedStyle(el).lineHeight) || 20;
          return el.getBoundingClientRect().height > lh * 1.4;
        })
        .map((el) => ({ uid: el.closest('.lrow')?.dataset.uid, text: el.textContent.trim() }));
      return { movedChipLabel, wrappedRows };
    }""")
    if name == "desktop":
        page.screenshot(path=str(out / f"{prefix}drawer-changes-desktop-1440x900.png"), full_page=False)

    changes_counts = {}
    for filt in ("all", "joined", "left", "moved", "permits"):
        page.click(f'#changes-filters button[data-changes-filter="{filt}"]')
        changes_counts[filt] = page.evaluate("() => document.querySelectorAll('#drawer-ledger .lrow').length")
    permits_empty = page.text_content("#drawer-ledger-empty").strip()
    page.click('#changes-filters button[data-changes-filter="all"]')
    first_six_uids = page.evaluate("() => [...document.querySelectorAll('#drawer-ledger .lrow')].slice(0, 6).map(r => Number(r.dataset.uid))")

    # Click UID 15 in Changes -> jumps to Board inspecting UID 15
    page.click('#drawer-ledger .lrow[data-uid="15"]')
    changes_row_jump = page.evaluate("""() => ({
      activeTab: document.querySelector('.tabs [aria-selected="true"]')?.dataset.tab ?? null,
      inspTitle: document.querySelector('#insp-title').textContent.trim(),
    })""")

    result["drawer_changes"] = {
        "overflow": changes_overflow,
        "moved_chip_label": changes_meta["movedChipLabel"],
        "wrapped_rows": changes_meta["wrappedRows"],
        "counts": changes_counts,
        "first_six_uids": first_six_uids,
        "permits_empty": permits_empty,
        "row_jump": changes_row_jump,
    }

    # 3. Switch to Proof tab
    page.click("#tab-proof")
    page.wait_for_timeout(150)
    proof_overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    if name == "mobile":
        page.screenshot(path=str(out / f"{prefix}drawer-proof-mobile-390x844.png"), full_page=False)
    page.click("#proof-sha-copy")
    page.wait_for_timeout(100)
    proof_copy_text = page.text_content("#proof-sha-copy").strip()

    result["drawer_proof"] = {
        "overflow": proof_overflow,
        "title": page.text_content("#proof-hero-title").strip(),
        "digest": page.text_content("#proof-sha-digest").strip(),
        "copy_feedback": proof_copy_text,
        "checks_count": page.evaluate("() => document.querySelectorAll('#proof-checks li').length"),
        "before_hash": page.text_content("#proof-before-hash").strip(),
        "after_hash": page.text_content("#proof-after-hash").strip(),
    }

    # Close drawer via Escape
    page.keyboard.press("Escape")
    page.wait_for_timeout(220)
    closed_by_esc = not page.evaluate("() => document.body.classList.contains('open')")

    # Trigger open from hero Joined row -> Changes tab with Joined filter active
    page.click("#row-joined")
    page.wait_for_timeout(200)
    joined_trigger = page.evaluate("""() => ({
      open: document.body.classList.contains('open'),
      tab: document.querySelector('.tabs [aria-selected="true"]')?.dataset.tab ?? null,
      filter: document.querySelector('#changes-filters button.on')?.dataset.changesFilter ?? null,
    })""")
    page.click("#drawer-close")
    page.wait_for_timeout(220)
    closed_by_x = not page.evaluate("() => document.body.classList.contains('open')")

    result["drawer_controls"] = {
        "closed_by_esc": closed_by_esc,
        "joined_trigger": joined_trigger,
        "closed_by_x": closed_by_x,
    }

    # 4. Export evidence JSON byte-for-byte check
    export_sel = "#export-mobile" if name == "mobile" else "#export"
    with page.expect_download() as info:
        page.click(export_sel)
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

    # 5. Compare other blocks + Load local diff JSON dynamic recompute
    compare_btn = "#compare-toggle-mobile" if name == "mobile" else "#compare-toggle"
    page.click(compare_btn)
    page.wait_for_timeout(120)
    compare_opened = page.is_visible("#compare-panel")
    alt_diff = make_synthetic_diff(json.loads(recorded_bytes.decode("utf-8")))
    alt_bytes = (json.dumps(alt_diff, indent=2) + "\n").encode("utf-8")
    alt_sha = hashlib.sha256(alt_bytes).hexdigest()
    with tempfile.TemporaryDirectory() as tmpdir:
        alt_file = Path(tmpdir) / "alt.diff.json"
        alt_file.write_bytes(alt_bytes)
        page.set_input_files("#file-input", str(alt_file))
        page.wait_for_timeout(200)
    loaded_alt = page.evaluate("""() => ({
      headline: document.querySelector('#headline').textContent.trim(),
      range: document.querySelector('#hero-range-blocks').textContent.trim(),
      sha: document.querySelector('#proof-sha-digest').textContent.trim(),
      resetVisible: !document.querySelector('#reset-recorded').hidden,
    })""")
    page.click("#reset-recorded")
    page.wait_for_timeout(200)
    restored_recorded = page.evaluate("""() => ({
      headline: document.querySelector('#headline').textContent.trim(),
      sha: document.querySelector('#proof-sha-digest').textContent.trim(),
    })""")
    page.click("#compare-close")

    result["compare_dynamic"] = {
        "opened": compare_opened,
        "alt_headline": loaded_alt["headline"],
        "alt_range": loaded_alt["range"],
        "alt_sha_matches": loaded_alt["sha"] == alt_sha,
        "reset_visible": loaded_alt["resetVisible"],
        "restored_headline": restored_recorded["headline"],
        "restored_sha_matches": restored_recorded["sha"] == recorded_sha,
    }

    # 6. Simulated scenario isolation check
    before_metrics = page.evaluate("() => [...document.querySelectorAll('[data-metric]')].map(e => [e.dataset.metric, e.textContent])")
    page.click("#sim-toggle-footer")
    page.wait_for_timeout(120)
    after_metrics = page.evaluate("() => [...document.querySelectorAll('[data-metric]')].map(e => [e.dataset.metric, e.textContent])")
    sim_info = {
        "visible": page.is_visible("#sim"),
        "title": page.text_content("#sim-title").strip(),
        "hatch": "repeating-linear-gradient" in page.evaluate("() => getComputedStyle(document.querySelector('#sim')).backgroundImage"),
        "real_metrics_unchanged": before_metrics == after_metrics,
        "overflow": page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth"),
    }
    page.click("#sim-close")
    result["simulation"] = sim_info

    result["overflow_after_interaction"] = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
    result.update(problems)
    context.close()
    return result


def failures(name, r, recorded_sha):
    bad = []
    if r["headline"] != "58 of 256 UIDs changed hands.":
        bad.append(f"headline: {r['headline']!r}")
    if r["netChip"] != "Finney · NetUID 1":
        bad.append(f"netChip: {r['netChip']!r}")
    if r["heroRange"] != "Block #9,592,562 → #9,642,956":
        bad.append(f"heroRange: {r['heroRange']!r}")
    if r["heroCells"] != 256 or r["heroChangedCells"] != 58 or r["previewRows"] != 5:
        bad.append(f"hero counts: cells={r['heroCells']} changed={r['heroChangedCells']} preview={r['previewRows']}")
    if r["minControlHeight"] < 44.0:
        small = [c for c in r["primaryControls"] if c["height"] < 44.0]
        bad.append(f"primary controls <44px: {small}")

    for label, arcs in (("hero", r["hero_arcs"]), ("drawer", r["drawer_board"]["arcs"])):
        pairs = [[a["from"], a["to"]] for a in arcs]
        if sorted(pairs) != sorted(EXPECTED_MOVES):
            bad.append(f"{label} arcs pairs={pairs}")
        for a in arcs:
            if a["tipClearanceSvg"] < 2.5 or a["tipClearancePx"] < 1.5 or a["overlapsCell"] or a["overlapsLabel"]:
                bad.append(f"{label} arc {a['from']}->{a['to']} overlap/clearance: {a}")

    db = r["drawer_board"]
    if db["overflow"] != 0:
        bad.append(f"drawer board overflow={db['overflow']}")
    if db["moved_chip_label"] != "Moved 3":
        bad.append(f"board moved chip label: {db['moved_chip_label']!r}")
    if not db["labels_above_arcs"]:
        bad.append("board labels are not rendered above move arrows")
    if db["filters"] != {"all": 58, "joined": 55, "left": 55, "moved": 6}:
        bad.append(f"board filters: {db['filters']}")
    if db["default_inspector"]["title"] != "UID 58" or db["default_inspector"]["beforeHotkey"] != "5DPhsT8oKLYskJrR8q82DJJPSQymuuJwDu6ihqQbboVF5sv4":
        bad.append(f"default inspector: {db['default_inspector']}")
    if not db["copy_feedback"]:
        bad.append("copy hotkey button did not trigger copied state")
    if db["jump_153"]["title"] != "UID 153" or db["jump_153"]["selected"] != "153":
        bad.append(f"jump_153: {db['jump_153']}")
    if db["select_80"]["title"] != "UID 80" or db["select_80"]["primaryArcs"] != [["80", "164"]]:
        bad.append(f"select_80: {db['select_80']}")
    if db["select_1"]["beforeHotkey"] != "5GWhsMskfnPseFhTgUHW2sMhLVsKf8yfTtYQBRs2JYf4Qyt3":
        bad.append(f"select_1: {db['select_1']}")
    if db["select_0"]["beforeHotkey"] != "5DeZniUr9K6P3RxSdeggQDH52wcH77KNkWJn9sZ94Bxy5MRQ":
        bad.append(f"select_0: {db['select_0']}")
    if db["kb_selected"] != "UID 1":
        bad.append(f"keyboard nav failed: {db['kb_selected']!r}")

    dc = r["drawer_changes"]
    if dc["overflow"] != 0:
        bad.append(f"drawer changes overflow={dc['overflow']}")
    if dc["moved_chip_label"] != "Moved 3":
        bad.append(f"changes moved chip label: {dc['moved_chip_label']!r}")
    if name == "desktop" and dc["wrapped_rows"]:
        bad.append(f"changes wrapped rows on desktop: {dc['wrapped_rows']}")
    if dc["counts"] != {"all": 58, "joined": 55, "left": 55, "moved": 6, "permits": 0}:
        bad.append(f"changes filters: {dc['counts']}")
    if dc["first_six_uids"] != [58, 153, 80, 164, 89, 127]:
        bad.append(f"changes ordering first 6: {dc['first_six_uids']}")
    if dc["permits_empty"] != EMPTY_PERMITS:
        bad.append(f"permits empty copy: {dc['permits_empty']!r}")
    if dc["row_jump"] != {"activeTab": "board", "inspTitle": "UID 15"}:
        bad.append(f"changes row jump: {dc['row_jump']}")

    dp = r["drawer_proof"]
    if dp["overflow"] != 0 or dp["digest"] != recorded_sha or dp["title"] != "Evidence verified in your browser" or dp["checks_count"] != 4 or dp["copy_feedback"] != "Copied":
        bad.append(f"drawer proof: {dp}")

    ctrl = r["drawer_controls"]
    if not (ctrl["closed_by_esc"] and ctrl["closed_by_x"] and ctrl["joined_trigger"] == {"open": True, "tab": "changes", "filter": "joined"}):
        bad.append(f"drawer controls: {ctrl}")

    if not r["export"]["identical_to_recorded_file"] or r["export"]["filename"] != "finney-netuid1-9592562-9642956.diff.json":
        bad.append(f"export: {r['export']}")

    cd = r["compare_dynamic"]
    if not (cd["opened"] and cd["alt_headline"] == "4 of 256 UIDs changed hands." and cd["alt_sha_matches"] and cd["reset_visible"] and cd["restored_headline"] == "58 of 256 UIDs changed hands." and cd["restored_sha_matches"]):
        bad.append(f"compare dynamic: {cd}")

    sim = r["simulation"]
    if not (sim["visible"] and sim["hatch"] and sim["real_metrics_unchanged"] and sim["title"] == "Simulated scenario, not chain data" and sim["overflow"] == 0):
        bad.append(f"simulation: {sim}")

    if name == "mobile":
        mf = r.get("mobileFade") or {}
        if mf.get("height") != "24px" or mf.get("pointerEvents") != "none" or "linear-gradient" not in (mf.get("backgroundImage") or ""):
            bad.append(f"mobile 24px fade invalid: {mf}")

    if r["scrollWidth"] != r["innerWidth"] or r["overflow_after_interaction"] != 0:
        bad.append(f"horizontal overflow: scrollWidth={r['scrollWidth']} innerWidth={r['innerWidth']} after={r['overflow_after_interaction']}")

    c = r["contrast"]
    if c["bodyOnCanvas"] < 10.0 or c["textOnCard"] < 12.0 or c["subOnCard"] < 6.0 or c["exportCta"] < 4.5:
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
    parser.add_argument("--prefix", default="")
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
            report[name] = check_viewport(browser, args.url, name, size, args.out, recorded, recorded_sha, args.prefix)
            problems[name] = failures(name, report[name], recorded_sha)
        browser.close()
    report["failures"] = problems
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if any(problems.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
