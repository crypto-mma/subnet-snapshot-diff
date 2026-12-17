"""Exercise the CLI and loopback UI evidence gates using the same inputs."""

import codecs
import copy
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import urlopen
from unittest.mock import patch

import serve
from snapshot_diff import FIXTURE, compare, headline, subline

ROOT = FIXTURE.parent
DIFF = ROOT / "finney-subnet-1.diff.json"
PAGE = ROOT / "index.html"
README = ROOT / "README.md"


class QuietHandler(serve.Handler):
    def log_message(self, *_args):
        pass


class MembershipEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.pair = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def replay_surfaces(self, pair, expected_error=None):
        with tempfile.TemporaryDirectory() as directory:
            snapshot = Path(directory) / "pair.json"
            snapshot.write_text(json.dumps(pair), encoding="utf-8")
            cli = subprocess.run(
                [sys.executable, str(FIXTURE.with_name("snapshot_diff.py")), "replay", str(snapshot)],
                capture_output=True, text=True, timeout=10, check=False,
            )
            expected_status = 422 if expected_error else 200
            self.assertEqual(cli.returncode, bool(expected_error))
            cli_body = json.loads(cli.stderr if expected_error else cli.stdout)
            with patch.object(serve, "FIXTURE", snapshot), HTTPServer(("127.0.0.1", 0), QuietHandler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    endpoint = f"http://127.0.0.1:{server.server_port}/example"
                    try:
                        response = urlopen(endpoint, timeout=5)
                    except HTTPError as error:
                        response = error
                    with response:
                        self.assertEqual(response.status, expected_status)
                        self.assertEqual(json.load(response), cli_body)
                finally:
                    server.shutdown()
                    thread.join()
            if expected_error:
                self.assertEqual(cli_body["code"], expected_error)
                for key in ("counts", "changes", "before", "after"):
                    self.assertNotIn(key, cli_body)
            return cli_body

    def test_actual_snapshots(self):
        result = self.replay_surfaces(self.pair)
        self.assertEqual(sum(result[side]["rows"] for side in ("before", "after")), 512)
        self.assertEqual(result["counts"]["hotkeys_added"], 55)
        self.assertEqual(result["counts"]["hotkeys_removed"], 55)
        self.assertEqual(result["counts"]["validator_permit_changes"], 0)
        self.assertTrue(all(result[side]["storage_cross_checked"] for side in ("before", "after")))
        self.assertIn((58, 153), {
            (row["before_uid"], row["after_uid"]) for row in result["changes"]["hotkey_uid_moves"]
        })

    def test_missing_uid_255(self):
        removed = self.pair["after"]["rows"].pop()
        self.assertEqual(removed["uid"], 255)
        result = self.replay_surfaces(self.pair, "incomplete_membership")
        self.assertIn("expected 256 UID rows", result["message"])

    def test_two_valid_snapshots_can_have_different_membership_counts(self):
        # Synthetic block-scoped evidence isolates the length rule. It is not a mainnet observation.
        after = self.pair["after"]
        after["hash"] = "0x" + "d" * 64
        after["membership_evidence"]["block_hash"] = after["hash"]
        after["membership_evidence"]["member_count"] = 255
        after["storage_cross_checked"] = False
        after["rows"].pop()
        result = self.replay_surfaces(self.pair)
        self.assertEqual((result["before"]["rows"], result["after"]["rows"]), (256, 255))
        self.assertEqual(result["counts"]["hotkeys_removed"], 56)
        self.assertFalse(result["after"]["storage_cross_checked"])

    def test_unknown_permit_downgrades_only_its_block(self):
        for affected, other in (("before", "after"), ("after", "before")):
            with self.subTest(affected=affected):
                pair = copy.deepcopy(self.pair)
                block = pair[affected]
                self.assertIs(block["storage_cross_checked"], True)
                row = next(row for row in block["rows"] if row["validator_permit"] is False)
                row["validator_permit"] = None
                result = self.replay_surfaces(pair)
                self.assertEqual(result["counts"]["unknown_validator_permits"], 1)
                self.assertEqual(result["counts"]["validator_permit_changes"], 0)
                self.assertEqual(result[affected]["permits_false"], 245)
                self.assertEqual(result[affected]["permits_unknown"], 1)
                self.assertEqual(result[affected]["rows"], 256)
                self.assertEqual(result[affected]["membership_evidence"], block["membership_evidence"])
                self.assertIs(result[affected]["storage_cross_checked"], False)
                self.assertIs(result[other]["storage_cross_checked"], True)

    def test_known_permits_do_not_promote_an_unchecked_block(self):
        self.pair["after"]["storage_cross_checked"] = False
        result = self.replay_surfaces(self.pair)
        self.assertIs(result["after"]["storage_cross_checked"], False)
        self.assertIs(result["before"]["storage_cross_checked"], True)

    def test_numeric_zero_is_not_a_permit(self):
        self.pair["after"]["rows"][0]["validator_permit"] = 0
        self.replay_surfaces(self.pair, "evidence_error")

    def test_legacy_fixture_requires_recapture(self):
        self.pair["schema"] = 1
        self.pair["after"].pop("membership_evidence")
        result = self.replay_surfaces(self.pair, "legacy_snapshot")
        self.assertIn("Recapture both blocks", result["message"])

    def test_evidence_cannot_be_reused_for_a_different_hash(self):
        self.pair["after"]["membership_evidence"]["block_hash"] = self.pair["before"]["hash"]
        self.replay_surfaces(self.pair, "evidence_error")


def embedded(element_id):
    match = re.search(
        rf'<script type="application/json" id="{element_id}">(.*?)</script>', PAGE.read_text(encoding="utf-8"), re.S)
    assert match, element_id
    return json.loads(match.group(1))


@contextmanager
def running_server():
    with HTTPServer(("127.0.0.1", 0), QuietHandler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join()


def fetch(url):
    try:
        response = urlopen(url, timeout=5)
    except HTTPError as error:
        response = error
    with response:
        return response.status, response.headers.get("Content-Type"), response.read()


class RecordedFinneyDiffTest(unittest.TestCase):
    """The published numbers are recomputed from the recorded snapshots, not trusted."""

    def setUp(self):
        self.recorded = json.loads(DIFF.read_text(encoding="utf-8"))
        self.replayed = compare(json.loads(FIXTURE.read_text(encoding="utf-8")), "offline")

    def test_replay_reproduces_the_recorded_live_diff(self):
        self.assertEqual(self.recorded["mode"], "live")
        self.assertEqual({**self.replayed, "mode": "live"}, self.recorded)

    def test_blocks_rows_and_permits(self):
        before, after = self.recorded["before"], self.recorded["after"]
        self.assertEqual((self.recorded["network"], self.recorded["netuid"]), ("finney", 1))
        self.assertEqual((before["height"], after["height"]), (9592562, 9642956))
        for block in (before, after):
            self.assertEqual(block["rows"], 256)
            self.assertEqual(block["membership_evidence"]["source"], "SubtensorModule.SubnetworkN")
            self.assertEqual(block["membership_evidence"]["member_count"], 256)
            self.assertEqual(block["membership_evidence"]["block_hash"], block["hash"])
            self.assertEqual((block["permits_true"], block["permits_false"], block["permits_unknown"]), (10, 246, 0))
            self.assertIs(block["storage_cross_checked"], True)

    def test_counts(self):
        self.assertEqual(self.recorded["counts"], {
            "hotkeys_added": 55, "hotkeys_removed": 55, "uid_replacements": 58,
            "hotkey_uid_moves": 3, "validator_permit_changes": 0, "unknown_validator_permits": 0,
        })

    def test_moved_hotkeys(self):
        moves = {(m["before_uid"], m["after_uid"]) for m in self.recorded["changes"]["hotkey_uid_moves"]}
        self.assertEqual(moves, {(58, 153), (80, 164), (89, 127)})

    def test_changed_uid_categories_match_the_board(self):
        changes = self.recorded["changes"]
        added = {row["hotkey"] for row in changes["hotkeys_added"]}
        removed = {row["hotkey"] for row in changes["hotkeys_removed"]}
        moved = {m["hotkey"] for m in changes["hotkey_uid_moves"]}
        kinds = {}
        for row in changes["uid_replacements"]:
            before = "left" if row["before_hotkey"] in removed else "moved" if row["before_hotkey"] in moved else "same"
            after = "joined" if row["after_hotkey"] in added else "moved" if row["after_hotkey"] in moved else "same"
            kinds.setdefault((before, after), set()).add(row["uid"])
        self.assertEqual({key: len(uids) for key, uids in kinds.items()},
                         {("left", "joined"): 52, ("moved", "joined"): 3, ("left", "moved"): 3})
        self.assertEqual(kinds[("moved", "joined")], {58, 80, 89})
        self.assertEqual(kinds[("left", "moved")], {153, 164, 127})

    def test_verdict_copy(self):
        self.assertEqual(headline(self.recorded), "Between block #9,592,562 and #9,642,956, 58 of 256 UIDs "
                         "on NetUID 1 changed hands. No validator permit changed.")
        self.assertEqual(subline(self.recorded), "256 rows at each block, cross-checked against SubnetworkN "
                         "· Captured 2026-12-03 17:58 UTC")


class SimulationTest(unittest.TestCase):
    def test_missing_permit_simulation_is_isolated(self):
        fixture_before = FIXTURE.read_bytes()
        simulated = serve.recorded_example(simulate=True)
        self.assertEqual(simulated["mode"], "simulated")
        self.assertEqual(simulated["counts"]["unknown_validator_permits"], 1)
        self.assertEqual(simulated["counts"]["validator_permit_changes"], 0)
        self.assertEqual(simulated["changes"]["unknown_validator_permits"][0]["side"], "after")
        self.assertEqual((simulated["after"]["permits_false"] + simulated["after"]["permits_true"],
                          simulated["after"]["permits_unknown"]), (255, 1))
        self.assertIs(simulated["after"]["storage_cross_checked"], False)
        self.assertIs(simulated["before"]["storage_cross_checked"], True)
        self.assertEqual(FIXTURE.read_bytes(), fixture_before)
        real = serve.recorded_example()
        self.assertEqual(real["counts"]["unknown_validator_permits"], 0)
        self.assertIs(real["after"]["storage_cross_checked"], True)


class StaticPageTest(unittest.TestCase):
    """index.html must paint the verified diff without any request."""

    def test_embedded_evidence_matches_recorded_diff(self):
        self.assertEqual(embedded("evidence"), json.loads(DIFF.read_text(encoding="utf-8")))

    def test_embedded_simulation_matches_server(self):
        self.assertEqual(embedded("simulated-evidence"), serve.recorded_example(simulate=True))

    def test_embedded_snapshot_slots_match_fixture(self):
        import hashlib
        slots = embedded("snapshot-slots")
        pair = json.loads(FIXTURE.read_text(encoding="utf-8"))
        self.assertEqual(len(slots["before"]), 256)
        self.assertEqual(len(slots["after"]), 256)
        self.assertEqual(slots["before"], [[r["hotkey"], r["validator_permit"]] for r in pair["before"]["rows"]])
        self.assertEqual(slots["after"], [[r["hotkey"], r["validator_permit"]] for r in pair["after"]["rows"]])
        self.assertEqual(slots["diff_sha256"], hashlib.sha256(DIFF.read_bytes()).hexdigest())
        self.assertEqual(slots["snapshots_sha256"], hashlib.sha256(FIXTURE.read_bytes()).hexdigest())

    def test_page_build_is_current(self):
        build = subprocess.run([sys.executable, str(ROOT / "scripts" / "build-page.py"), "--check"],
                               capture_output=True, text=True, timeout=30, check=False)
        self.assertEqual(build.returncode, 0, build.stderr)

    def test_static_markup_carries_the_verdict_before_scripts_run(self):
        page = PAGE.read_text(encoding="utf-8")
        recorded = json.loads(DIFF.read_text(encoding="utf-8"))
        headline_match = re.search(r'<h1 id="headline">(.*?)</h1>', page, re.S)
        self.assertIsNotNone(headline_match)
        headline_text = re.sub(r"<[^>]+>", "", headline_match.group(1)).strip()
        expected_headline = f"{recorded['counts']['uid_replacements']} of {recorded['before']['rows']} UIDs changed hands."
        self.assertEqual(headline_text, expected_headline)
        self.assertIn("Finney · NetUID 1", page)
        self.assertIn("#9,592,562", page)
        self.assertIn("#9,642,956", page)
        self.assertIn("256 rows at each block", page)
        self.assertIn("matching SubnetworkN", page)
        self.assertIn("No validator permit changed.", page)
        metrics = dict(re.findall(r'data-metric="([a-z_]+)">(\d+)<', page))
        self.assertEqual(metrics, {
            "uid_replacements": "58",
            "rows": "256",
            "hotkeys_added": "55",
            "hotkeys_removed": "55",
            "hotkey_uid_moves": "3",
            "validator_permit_changes": "0",
        })

    def test_clear_ledger_views_tokens_and_zero_fake_data(self):
        page = PAGE.read_text(encoding="utf-8")
        for required in (
            "Evidence details",
            "Churn ledger",
            "Snapshot integrity",
            "Export evidence JSON",
            "Compare other blocks",
            "Show simulated scenario",
            "Simulated scenario, not chain data",
            "5DPhsT8oKLYskJrR8q82DJJPSQymuuJwDu6ihqQbboVF5sv4",
            "5HYz2rgi9JaZjfkd6qcYCQLe2UNccnQ6ivzRK4YjAtC8967f",
            "6c37965c187c8e1ffd9bf608b03ae82ea677d79374f9e5553653135713c02db2",
            "data-tab=\"board\"",
            "data-tab=\"changes\"",
            "data-tab=\"proof\"",
            "data-board-filter=\"moved\"",
            "data-changes-filter=\"permits\"",
            "<span>Moved 3</span>",
            "Moved to UID 153, new hotkey joined",
            "board-labels",
            ".mbar::before",
            "crypto.subtle.digest",
            "findEndT",
            "rectOutsideDist",
            "#F3F4F2",
            "#B5561D",
            "#0B7364",
            "#C2352B",
            "#2F5BD0",
        ):
            self.assertIn(required, page)
        for fake in (
            "EPOCH WINDOW 140",
            "5F3sa2TJAWMqDhXG6jhV4N8ko9SxwGy8TpaNS1repo5EYjQX",
            "5GrwvaEF5zXb26Fz9rcQpDWS57CtERHpNehXCPcNoHGKutQY",
            "5FHneW46xGXgs5mUiveU4sbTyGBzmstUspZC92UhjJM694ty",
            "0x9f4a...c81e",
            "14,280.4 TAO",
            "18,950.2 TAO",
            "4,669.8 TAO",
            "0.0042",
            "0.0056",
            "0x8f4e2b91c0d7a3e6f5129a8b4c7d0e1f2a3b4c5d6e7f8091a2b3c4d5e6f70819",
            "cdn.tailwindcss.com",
            "fonts.googleapis.com",
            "256/256 Rows Verified",
            "Moved 6",
        ):
            self.assertNotIn(fake, page)

    def test_page_makes_no_external_requests(self):
        page = PAGE.read_text(encoding="utf-8")
        self.assertNotRegex(page, r'<(script|link)[^>]+(src|href)="https?://')
        self.assertNotIn("@import", page)

    def test_no_forbidden_copy(self):
        forbidden = [chr(0x2014), " ".join(["256", "of", "256", "matched"]),
                     " ".join(["256", "of", "256", "rows", "matched"])]
        for path in (PAGE, README):
            text = path.read_text(encoding="utf-8")
            for phrase in forbidden:
                with self.subTest(path=path.name, phrase=phrase):
                    self.assertNotIn(phrase, text)


class ServerRoutesTest(unittest.TestCase):
    def test_page_and_static_files(self):
        with running_server() as base:
            for path in ("/", "/index.html"):
                status, media_type, body = fetch(base + path)
                self.assertEqual((status, media_type), (200, "text/html; charset=utf-8"))
                self.assertEqual(body, PAGE.read_bytes())
            status, media_type, body = fetch(base + "/finney-subnet-1.diff.json")
            self.assertEqual((status, body), (200, DIFF.read_bytes()))
            self.assertTrue(media_type.startswith("application/json"))
            self.assertEqual(fetch(base + "/finney-subnet-1.snapshots.json")[2], FIXTURE.read_bytes())
            self.assertEqual(fetch(base + "/serve.py")[0], 404)
            self.assertEqual(fetch(base + "/../README.md")[0], 404)

    def test_api_routes(self):
        with running_server() as base:
            for path in ("/api/example", "/example"):
                status, _, body = fetch(base + path)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body), serve.recorded_example())
            for path in ("/api/simulated", "/unknown-example"):
                status, _, body = fetch(base + path)
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["mode"], "simulated")
            for query in ("", "?netuid=1&before=1", "?netuid=x&before=1&after=2"):
                status, _, body = fetch(base + "/api/compare" + query)
                self.assertEqual(status, 422)
                self.assertEqual(json.loads(body)["code"], "input_error")

    def test_api_compare_runs_live_comparison(self):
        pair = json.loads(FIXTURE.read_text(encoding="utf-8"))
        with patch.object(serve, "live", return_value=pair) as live, running_server() as base:
            status, _, body = fetch(base + "/api/compare?netuid=1&before=9592562&after=9642956&check_storage=on")
        self.assertEqual(status, 200)
        live.assert_called_once_with(1, "9592562", "9642956", check_storage=True)
        self.assertEqual(json.loads(body), {**serve.recorded_example(), "mode": "live"})


class ToolingTest(unittest.TestCase):
    @staticmethod
    def load(name):
        spec = importlib.util.spec_from_file_location(name.replace("-", "_"), ROOT / "scripts" / name)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_hygiene_rules_catch_banned_strings(self):
        rules = [pattern for _, pattern in self.load("lint-hygiene.py").RULES]
        samples = [chr(0x2014), "/" + "Users" + "/someone", " ".join(["256", "of", "256", "rows", "matched"]),
                   codecs.decode("s-yno-wq/fhofarg", "rot13"), codecs.decode("Fnatjbb", "rot13")]
        for sample in samples:
            with self.subTest(sample=sample.encode("unicode_escape")):
                self.assertTrue(any(pattern.search(sample) for pattern in rules))
        self.assertFalse(any(pattern.search(README.read_text(encoding="utf-8")) for pattern in rules))

    def test_strict_submit_check_requires_a_video_url(self):
        text = (ROOT / "submission.yaml").read_text(encoding="utf-8")
        text = re.sub(r"(?m)^(  (url|status)): (?!https://(github|crypto)).*$", r"\1: pending_youtube_upload", text)
        script = str(ROOT / "scripts" / "submit-check.py")
        with tempfile.TemporaryDirectory() as directory:
            pending = Path(directory) / "submission.yaml"
            pending.write_text(text, encoding="utf-8")
            runs = {flag: subprocess.run([sys.executable, script, "--submission", str(pending), *flag],
                                         capture_output=True, text=True, timeout=60, check=False)
                    for flag in ((), ("--local",))}
        self.assertEqual(runs[()].returncode, 1)
        self.assertIn("FAIL  demo_video.url is a YouTube URL", runs[()].stdout)
        self.assertEqual(runs[("--local",)].returncode, 0, runs[("--local",)].stdout)

    def test_submission_yaml_subset_parser(self):
        parse = self.load("submit-check.py").parse_yaml
        self.assertEqual(parse('a: 1\nb:\n  c: "x: y"\n  d:\n    - 58 -> 153\n    - true\n'),
                         {"a": 1, "b": {"c": "x: y", "d": ["58 -> 153", True]}})
        with self.assertRaises(ValueError):
            parse("a: 1\na: 2\n")


if __name__ == "__main__":
    unittest.main()
