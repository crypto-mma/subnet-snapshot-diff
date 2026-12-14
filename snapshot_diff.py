#!/usr/bin/env python3
"""Compare two finalized Finney metagraph snapshots without a wallet."""

import argparse
import asyncio
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ARCHIVE = "wss://archive.chain.opentensor.ai:443"
BLOCK_HASH = re.compile(r"0x[0-9a-fA-F]{64}")
HOTKEY = re.compile(r"[1-9A-HJ-NP-Za-km-z]{47,49}")
FIXTURE = Path(__file__).with_name("finney-subnet-1.snapshots.json")
MEMBER_COUNT_SOURCE = "SubtensorModule.SubnetworkN"


class DiffError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def need(condition, code, message):
    if not condition:
        raise DiffError(code, message)


def snapshot_rows(graph, netuid, block, member_count):
    need(isinstance(graph, dict), "evidence_error", f"Block {block}: no metagraph payload.")
    count, keys = graph.get("num_uids"), graph.get("hotkeys")
    need(
        graph.get("netuid") == netuid and type(count) is int and count == member_count
        and isinstance(keys, list) and len(keys) == count,
        "evidence_error", f"Block {block}: incomplete metagraph membership or unexpected subnet.",
    )
    permits = graph.get("validator_permit")
    if permits is None:
        permits = []
    need(
        isinstance(permits, list) and len(permits) <= count
        and all(type(value) is bool or value is None for value in permits),
        "evidence_error", f"Block {block}: malformed validator permit vector.",
    )
    return validate_rows([
        {"uid": uid, "hotkey": key, "validator_permit": permits[uid] if uid < len(permits) else None}
        for uid, key in enumerate(keys)
    ])


def validate_rows(rows):
    need(isinstance(rows, list), "evidence_error", "Snapshot rows are missing.")
    seen = set()
    for uid, row in enumerate(rows):
        need(
            isinstance(row, dict) and type(row.get("uid")) is int and row["uid"] == uid
            and isinstance(row.get("hotkey"), str) and HOTKEY.fullmatch(row["hotkey"])
            and row["hotkey"] not in seen and "validator_permit" in row
            and (type(row["validator_permit"]) is bool or row["validator_permit"] is None),
            "evidence_error", f"Invalid or duplicate membership at UID {uid}.",
        )
        seen.add(row["hotkey"])
    return rows


async def resolve_block(raw, reference, head_height):
    text = str(reference)
    if text.isascii() and text.isdecimal() and len(text) <= 10:
        height = int(text)
        need(height <= head_height, "unfinalized_block", f"Height {height} exceeds finalized height {head_height}.")
        block_hash = await raw.rpc_request("chain_getBlockHash", [height])
    elif BLOCK_HASH.fullmatch(text):
        block_hash = text.lower()
        header = await raw.rpc_request("chain_getHeader", [block_hash])
        need(header is not None, "block_unknown", f"Unknown header for {block_hash}.")
        height = header_height(header)
        need(height <= head_height, "unfinalized_block", f"Height {height} exceeds finalized height {head_height}.")
        canonical = await raw.rpc_request("chain_getBlockHash", [height])
        need(canonical == block_hash, "noncanonical_block", f"Hash is not canonical at height {height}.")
    else:
        raise DiffError("input_error", "Use a nonnegative block height or a 0x-prefixed 32-byte hash.")
    need(isinstance(block_hash, str) and BLOCK_HASH.fullmatch(block_hash), "block_unknown", f"No hash for height {height}.")
    return {"height": height, "hash": block_hash}


def header_height(header):
    value = header.get("number") if isinstance(header, dict) else None
    need(isinstance(value, str) and re.fullmatch(r"0x[0-9a-fA-F]+", value), "evidence_error", "Invalid RPC block header.")
    return int(value, 16)


async def read_snapshot(rpc, netuid, block, check_storage):
    block_hash = block["hash"]
    height = block["height"]
    pallet = "SubtensorModule"
    graph = await rpc.runtime_call("SubnetInfoRuntimeApi", "get_metagraph", [netuid], block_hash=block_hash)
    exists = await rpc.query(pallet, "NetworksAdded", [netuid], block_hash)
    if graph is None and exists is False:
        raise DiffError("subnet_absent", f"NetUID {netuid} did not exist at block {height}.")
    need(exists is True, "evidence_error", f"Block {height}: subnet existence could not be confirmed.")
    need(await rpc.storage_exists(pallet, "SubnetworkN", [netuid], block_hash) is True,
         "evidence_error", f"Block {height}: official storage member count is absent.")
    count = await rpc.query(pallet, "SubnetworkN", [netuid], block_hash)
    need(type(count) is int and 0 <= count <= 65535, "evidence_error",
         f"Block {height}: official storage member count is unavailable.")
    rows = snapshot_rows(graph, netuid, height, count)
    checked = False
    if check_storage:
        keys = await rpc.query_batch(pallet, "Keys", [[netuid, row["uid"]] for row in rows], block_hash)
        permits = await rpc.query(pallet, "ValidatorPermit", [netuid], block_hash)
        need(keys == [row["hotkey"] for row in rows], "evidence_error", f"Block {height}: storage hotkeys disagree.")
        need(
            isinstance(permits, list) and len(permits) == count
            and all(type(value) is bool for value in permits)
            and permits == [row["validator_permit"] for row in rows],
            "evidence_error", f"Block {height}: storage permits are incomplete or disagree.",
        )
        checked = True
    return {
        **block,
        "membership_evidence": {"source": MEMBER_COUNT_SOURCE, "block_hash": block_hash, "member_count": count},
        "storage_cross_checked": checked,
        "rows": rows,
    }


async def fetch_pair(netuid, before_ref, after_ref, check_storage):
    try:
        from bittensor._substrate import RpcSubstrate
    except ImportError as error:
        raise DiffError("setup_error", "Install requirements.txt in the Python environment running the tool.") from error

    need(type(netuid) is int and 0 <= netuid <= 65535, "input_error", "NetUID must be 0–65535.")
    rpc = RpcSubstrate(ARCHIVE)
    try:
        await rpc.connect()
        finalized_hash = await rpc.raw.get_chain_finalised_head()
        need(isinstance(finalized_hash, str) and BLOCK_HASH.fullmatch(finalized_hash), "evidence_error", "Finalized head hash is missing.")
        finalized_height = header_height(await rpc.raw.rpc_request("chain_getHeader", [finalized_hash]))
        before = await resolve_block(rpc.raw, before_ref, finalized_height)
        after = await resolve_block(rpc.raw, after_ref, finalized_height)
        need(before["height"] < after["height"], "input_error", "The second block must be later than the first.")
        return {
            "schema": 2, "network": "finney", "netuid": netuid, "endpoint": ARCHIVE,
            "captured_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "finalized_head": {"height": finalized_height, "hash": finalized_hash},
            "before": await read_snapshot(rpc, netuid, before, check_storage),
            "after": await read_snapshot(rpc, netuid, after, check_storage),
        }
    finally:
        await rpc.close()


def compare(pair, mode):
    if isinstance(pair, dict) and pair.get("schema") == 1:
        raise DiffError(
            "legacy_snapshot",
            "This snapshot predates per-block membership evidence. "
            "Recapture both blocks with live ... --check-storage --save-snapshots FILE.",
        )
    need(
        isinstance(pair, dict) and pair.get("schema") == 2 and pair.get("network") == "finney"
        and type(pair.get("netuid")) is int and 0 <= pair["netuid"] <= 65535,
        "evidence_error", "Unexpected snapshot format.",
    )
    head, before, after = (pair.get(key) for key in ("finalized_head", "before", "after"))
    for block in (head, before, after):
        need(
            isinstance(block, dict) and type(block.get("height")) is int and block["height"] >= 0
            and isinstance(block.get("hash"), str) and BLOCK_HASH.fullmatch(block["hash"]),
            "evidence_error", "Missing block height or hash in snapshot evidence.",
        )
    need(
        before["height"] < after["height"] <= head["height"] and before["hash"] != after["hash"],
        "evidence_error", "Snapshot blocks are inconsistent with the recorded finalized head.",
    )
    old_rows, new_rows = (verified_membership(snapshot) for snapshot in (before, after))
    old = {row["hotkey"]: row for row in old_rows}
    new = {row["hotkey"]: row for row in new_rows}
    common = sorted(old.keys() & new.keys())
    changes = {
        "hotkeys_added": [new[key] for key in sorted(new.keys() - old.keys())],
        "hotkeys_removed": [old[key] for key in sorted(old.keys() - new.keys())],
        "uid_replacements": [
            {"uid": earlier["uid"], "before_hotkey": earlier["hotkey"], "after_hotkey": later["hotkey"]}
            for earlier, later in zip(old_rows, new_rows) if earlier["hotkey"] != later["hotkey"]
        ],
        "hotkey_uid_moves": [
            {"hotkey": key, "before_uid": old[key]["uid"], "after_uid": new[key]["uid"]}
            for key in common if old[key]["uid"] != new[key]["uid"]
        ],
        "validator_permit_changes": [],
        "unknown_validator_permits": [
            {"side": side, "uid": row["uid"], "hotkey": row["hotkey"]}
            for side, rows in (("before", old_rows), ("after", new_rows))
            for row in rows if row["validator_permit"] is None
        ],
    }
    for key in common:
        previous, current = old[key]["validator_permit"], new[key]["validator_permit"]
        if previous is not None and current is not None and previous != current:
            changes["validator_permit_changes"].append({
                "hotkey": key, "before_uid": old[key]["uid"], "after_uid": new[key]["uid"],
                "before": previous, "after": current,
            })
    return {
        "status": "ok", "mode": mode, "network": pair["network"], "netuid": pair["netuid"],
        "endpoint": pair.get("endpoint"), "captured_at_utc": pair.get("captured_at_utc"),
        "finalized_head": head,
        "before": block_summary(before, old_rows), "after": block_summary(after, new_rows),
        "counts": {key: len(items) for key, items in changes.items()}, "changes": changes,
    }


def verified_membership(block):
    evidence = block.get("membership_evidence")
    need(
        isinstance(evidence, dict) and evidence.get("source") == MEMBER_COUNT_SOURCE
        and evidence.get("block_hash") == block["hash"]
        and type(evidence.get("member_count")) is int and 0 <= evidence["member_count"] <= 65535,
        "evidence_error", f"Block {block['height']}: missing or mismatched membership evidence.",
    )
    rows = validate_rows(block.get("rows"))
    count = evidence["member_count"]
    need(
        len(rows) == count,
        "incomplete_membership", f"Block {block['height']}: expected {count} UID rows from "
        f"{MEMBER_COUNT_SOURCE}, received {len(rows)}.",
    )
    return rows


def block_summary(block, rows):
    permits_unknown = sum(row["validator_permit"] is None for row in rows)
    return {
        "height": block["height"], "hash": block["hash"], "rows": len(rows),
        "membership_evidence": block["membership_evidence"],
        "permits_true": sum(row["validator_permit"] is True for row in rows),
        "permits_false": sum(row["validator_permit"] is False for row in rows),
        "permits_unknown": permits_unknown,
        "storage_cross_checked": block.get("storage_cross_checked") is True and permits_unknown == 0,
    }


def headline(result):
    """One-sentence verdict shown at the top of the page. index.html renders the same words."""
    rows = max(result["before"]["rows"], result["after"]["rows"])
    permits = result["counts"]["validator_permit_changes"]
    permit_text = ("No validator permit changed." if permits == 0
                   else f"{permits} validator {'permit' if permits == 1 else 'permits'} changed.")
    return (
        f"Between block #{result['before']['height']:,} and #{result['after']['height']:,}, "
        f"{result['counts']['uid_replacements']} of {rows} UIDs on NetUID {result['netuid']} changed hands. "
        f"{permit_text}"
    )


def subline(result):
    """Row coverage and capture time line under the verdict."""
    before, after = result["before"]["rows"], result["after"]["rows"]
    if before == after:
        text = f"{before} rows at each block, cross-checked against SubnetworkN"
    else:
        text = f"{before} rows at the earlier block and {after} at the later, each cross-checked against SubnetworkN"
    unknown = result["counts"]["unknown_validator_permits"]
    if unknown:
        text += f" · {unknown} unknown {'permit' if unknown == 1 else 'permits'} excluded"
    if result.get("captured_at_utc"):
        moment = datetime.fromisoformat(result["captured_at_utc"]).astimezone(timezone.utc)
        text += f" · Captured {moment:%Y-%m-%d %H:%M} UTC"
    return text


def live(netuid, before, after, check_storage=False):
    return asyncio.run(asyncio.wait_for(fetch_pair(netuid, before, after, check_storage), timeout=120))


def error_result(error):
    code = error.code if isinstance(error, DiffError) else "rpc_error"
    message = str(error) or type(error).__name__
    if isinstance(error, TimeoutError):
        message = "Public archive RPC timed out. No live comparison was produced."
    elif isinstance(error, (FileNotFoundError, PermissionError, json.JSONDecodeError)):
        code = "io_error"
    return {"status": "error", "code": code, "message": message}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    paths = parser.add_subparsers(dest="command", required=True)
    query = paths.add_parser("live", help="Read two finalized Finney blocks")
    query.add_argument("netuid", type=int)
    query.add_argument("before")
    query.add_argument("after")
    query.add_argument("--check-storage", action="store_true")
    query.add_argument("--save-snapshots", type=Path)
    replay = paths.add_parser("replay", help="Recompute a diff offline from recorded snapshots")
    replay.add_argument("snapshots", nargs="?", type=Path, default=FIXTURE)
    args = parser.parse_args()
    try:
        if args.command == "live":
            pair = live(args.netuid, args.before, args.after, args.check_storage)
            result = compare(pair, "live")
            if args.save_snapshots:
                with args.save_snapshots.open("x", encoding="utf-8") as stream:
                    json.dump(pair, stream, indent=2)
                    stream.write("\n")
        else:
            result = compare(json.loads(args.snapshots.read_text(encoding="utf-8")), "offline")
    except Exception as error:
        print(json.dumps(error_result(error), indent=2), file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
