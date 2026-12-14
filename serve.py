"""Serve the comparison page and its JSON routes on loopback only."""

import argparse
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from snapshot_diff import FIXTURE, DiffError, compare, error_result, live, need

PAGE = Path(__file__).with_name("index.html")
STATIC = {
    "/finney-subnet-1.diff.json": (Path(__file__).with_name("finney-subnet-1.diff.json"), "application/json; charset=utf-8"),
    "/finney-subnet-1.snapshots.json": (FIXTURE, "application/json; charset=utf-8"),
}
EXAMPLE_ROUTES = {"/example": False, "/api/example": False, "/unknown-example": True, "/api/simulated": True}
COMPARE_ROUTES = ("/compare", "/api/compare")


def recorded_example(simulate=False):
    pair = json.loads(FIXTURE.read_text(encoding="utf-8"))
    if not simulate:
        return compare(pair, "offline")

    # A fresh copy is loaded for each request. Keep the real evidence untouched.
    before_keys = {row["hotkey"] for row in pair["before"]["rows"]}
    row = next(row for row in pair["after"]["rows"] if row["hotkey"] in before_keys)
    row["validator_permit"] = None
    result = compare(pair, "simulated")
    result["simulation"] = "One later-block validator permit was intentionally withheld."
    return result


class Handler(BaseHTTPRequestHandler):
    def send_payload(self, status, media_type, body):
        self.send_response(status)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        request = urlsplit(self.path)
        if request.path in ("/", "/index.html"):
            self.send_payload(200, "text/html; charset=utf-8", PAGE.read_bytes())
            return
        if request.path in STATIC:
            path, media_type = STATIC[request.path]
            self.send_payload(200, media_type, path.read_bytes())
            return
        if request.path not in EXAMPLE_ROUTES and request.path not in COMPARE_ROUTES:
            self.send_error(404)
            return
        status = 200
        try:
            if request.path in EXAMPLE_ROUTES:
                result = recorded_example(simulate=EXAMPLE_ROUTES[request.path])
            else:
                values = parse_qs(request.query)
                need(
                    all(len(values.get(key, [])) == 1 for key in ("netuid", "before", "after")),
                    "input_error", "Enter a NetUID and two block references.",
                )
                netuid = values["netuid"][0]
                need(netuid.isascii() and netuid.isdecimal() and len(netuid) <= 5,
                     "input_error", "NetUID must be 0–65535.")
                pair = live(
                    int(netuid), values["before"][0], values["after"][0],
                    check_storage=values.get("check_storage") == ["on"],
                )
                result = compare(pair, "live")
        except Exception as error:
            status = 422 if isinstance(error, DiffError) else 502
            result = error_result(error)
        self.send_payload(status, "application/json; charset=utf-8", json.dumps(result).encode())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8766)
    address = ("127.0.0.1", parser.parse_args().port)
    with HTTPServer(address, Handler) as server:
        print(f"Subnet Snapshot Diff · http://{address[0]}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
