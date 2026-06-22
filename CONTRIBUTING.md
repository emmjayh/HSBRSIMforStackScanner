# Contributing to HSBRSIM

HSBRSIM is an unofficial Hearthstone Battlegrounds simulator. Contributions
should improve deterministic simulator correctness, card coverage, benchmark
quality, or report/debug tooling.

## Local Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -e ".[dev]"
```

On macOS/Linux:

```bash
python -m venv .venv
./.venv/bin/python -m pip install -e ".[dev]"
```

## Before Opening a PR

Run the focused tests that cover your change:

```bash
python -m pytest hsrl/tests -q
```

For benchmark/report changes, also run a small deterministic smoke:

```bash
python tools/run_benchmark.py --games 10 --workers 1 --hero-selection rotate --real-only --no-anomaly --validate-mode action --out-dir benchmark_runs/smoke --keep-jsonl
```

Generated output under `benchmark_runs/`, local trajectories, checkpoints,
logs, and local `hsdata/` checkouts are intentionally ignored. Do not commit
large benchmark reports or machine-local paths.

## Card Correctness Standard

Card behavior should match the live Battlegrounds card text and known
mechanics. If a card cannot be implemented exactly yet, prefer a documented
gap over an approximate effect that silently produces misleading strategy
data.

For card or mechanic fixes, include:

- Card ID and card name.
- The exact expected behavior.
- A minimal test that fails before the fix and passes after it.
- Any affected trigger, death, summon, aura, copy, transform, discover, or
  board-full rules.

## Reporting Simulator Bugs

Good simulator bug reports include:

- HSBRSIM commit SHA, if available.
- Patch/data version shown in the report.
- Seed, policy, hero list, and command line.
- Final board state or `games.jsonl` excerpt when available.
- Expected result and actual result.

Use small repro cases when possible. Large strategy runs are useful for
finding suspicious patterns, but mechanic fixes should land with targeted
tests.

## Data Sources

The tracked `data/*.json` files are generated caches. If you need to refresh
from HearthSim data, clone `https://github.com/HearthSim/hsdata.git` into a
local `hsdata/` directory, regenerate the JSON caches, and commit only the
resulting source and cache changes that are needed.

## Legal / Safety Notes

This project is not affiliated with or endorsed by Blizzard Entertainment.
The simulator is intended for offline analysis and testing. Do not add code
that automates, controls, reads private memory from, or interacts directly
with the Hearthstone game client.
