# Subnet Snapshot Diff

![Subnet Snapshot Diff](docs/thumbnail-1280x720.png)

Compare who held each UID of a Bittensor subnet at two finalized Finney blocks. The tool separates a slot taken over by a new hotkey from a continuing hotkey that moved to another slot, reports validator permit changes, and exports the evidence with both block hashes. Read-only: no wallet, no API key, no signing.

**Live page:** https://crypto-mma.github.io/subnet-snapshot-diff/ (static, opens on the recorded Finney diff with no backend)

**Demo video:** https://youtu.be/bsvp_kijUeA (2:02 walkthrough)

## Recorded result: Finney NetUID 1

> Between block #9,592,562 and #9,642,956, 58 of 256 UIDs on NetUID 1 changed hands. No validator permit changed.

| | Earlier | Later |
| --- | --- | --- |
| Height | 9,592,562 | 9,642,956 |
| Block hash | `0x9f208429266feb2480d55105f100cd7f9c1977fd488b3ef852dfad868051aa22` | `0x6d646ea38e435aa5027cfcafbf205f701813a6431c87f4b39977ead02f2dfe8a` |
| UID rows, checked against `SubtensorModule.SubnetworkN` | 256 rows, count 256 | 256 rows, count 256 |
| Validator permits true / false / unknown | 10 / 246 / 0 | 10 / 246 / 0 |
| Hotkeys and permits cross-checked against chain storage | yes | yes |

- 55 hotkeys joined and 55 left.
- 58 UIDs changed hands: 52 went from a departed hotkey to a new one, 3 were vacated by a hotkey that moved and taken by a new one, and 3 received a hotkey that moved in.
- 3 continuing hotkeys moved UID: UID 58 → 153, UID 80 → 164, UID 89 → 127.
- 0 validator permit changes for hotkeys present at both blocks.

Captured 2026-12-03 17:58 UTC from `wss://archive.chain.opentensor.ai:443`. Changes that happened and reverted between the two blocks are outside this comparison. Files: [recorded snapshots](finney-subnet-1.snapshots.json), [recorded diff](finney-subnet-1.diff.json).

## Browser

The page draws all 256 UIDs as a 16x16 board. Each changed cell is split on the diagonal: the top-left triangle is the earlier holder, the bottom-right the later one (red left, teal joined, blue moved UID). Selecting a moved UID highlights the arc to the slot its hotkey moved to.

- Click a cell or a row to see full SS58 hotkeys with copy buttons. Arrow keys, Enter, and Esc work on the board.
- Filter by joined, left, moved, or permit changes.
- **Export evidence JSON** downloads the diff byte for byte as recorded.
- **Show simulated scenario** opens a separately marked section that withholds one permit in memory, to show how missing evidence is reported. It never touches the real board, counts, or export.
- **Compare other blocks** loads any diff JSON produced by the CLI from your device, or runs a live comparison when the page is served by `serve.py`.

## Quickstart

Python 3.10 or newer. Replay, tests, and the local server need no network and no third-party packages.

```sh
python3 snapshot_diff.py replay          # recompute the diff from the recorded snapshots
python3 serve.py                         # http://127.0.0.1:8766/
```

For a fresh read from the public Finney archive:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python snapshot_diff.py live 1 9592562 9642956 --check-storage --save-snapshots refreshed.snapshots.json > my.diff.json
.venv/bin/python serve.py                # enables Compare live in the browser
```

The CLI accepts heights or canonical block hashes. `--check-storage` compares every hotkey and permit with the `Keys` and `ValidatorPermit` storage entries. Open `my.diff.json` on the live page with **Compare other blocks**, **Load local diff JSON**. The server binds to loopback only; pass `--port` if 8766 is busy.

## Evidence rules

- Both blocks must be finalized, and a hash must be canonical at its height.
- At each block the metagraph row count must equal `SubtensorModule.SubnetworkN` stored at that same hash. A short read is an error, never a smaller diff.
- Schema 2 snapshots keep each block's member count, its storage source, and its block hash, and replays check every row against them. Evidence copied from another block is rejected.
- A missing permit is `null`: it is excluded from true and false counts and from permit changes, and it marks that block's storage cross-check incomplete.

## Verification

```sh
make test                 # CLI, server routes, page parity, simulation isolation
make lint-hygiene         # banned strings and identity checks across files and commits
make submit-check         # artifacts, submission.yaml, and figure parity across diff, page, README
make submit-check-strict  # same, and requires the demo video URL
python3 scripts/browser-check.py https://crypto-mma.github.io/subnet-snapshot-diff/   # needs playwright
```

`index.html` embeds the recorded diff and fonts so it paints at first render and works offline. After changing the recorded data, run `make page`.

## License

MIT. IBM Plex fonts are under the SIL Open Font License ([fonts/OFL.txt](fonts/OFL.txt)).
