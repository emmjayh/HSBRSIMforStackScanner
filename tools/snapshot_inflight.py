"""
Snapshot in-flight shard state before a hard pause.
Writes a JSON manifest the resume plan can use to know exactly which
shards need --resume and what their seed range is.
"""
from __future__ import annotations
import argparse
import json
import os
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = REPO_ROOT / "benchmark_runs" / "strategy-200k-trained-noanomaly"

sys.path.insert(0, str(Path(__file__).parent))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Snapshot in-flight benchmark shard state.")
    parser.add_argument("--shards-dir", type=Path, default=DEFAULT_PLAN_DIR / "shards")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_PLAN_DIR / "manifest.json")
    parser.add_argument("--out", type=Path, default=None)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    shards_dir = args.shards_dir
    manifest_path = args.manifest
    out_path = args.out or shards_dir.parent / "pause_snapshot.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    seeds_by_shard = {}
    for s in manifest["shards"]:
        seeds_by_shard[s["id"]] = (s["seed_start"], s["seed_end_exclusive"])

    in_flight = []
    for entry in sorted(shards_dir.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("shard-"):
            continue
        games = entry / "games.jsonl"
        summary = entry / "summary.json"
        if summary.exists():
            continue
        if not games.exists():
            continue
        with games.open("r", encoding="utf-8") as f:
            rows = sum(1 for _ in f)
        mtime = games.stat().st_mtime
        seed_start, seed_end = seeds_by_shard.get(entry.name, (None, None))
        # figure out which seeds are already covered: rows games, starting from seed_start
        in_flight.append({
            "shard": entry.name,
            "rows": rows,
            "expected": 1000,
            "seed_start": seed_start,
            "seed_end_exclusive": seed_end,
            "last_write": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(mtime)),
            "age_min": (time.time() - mtime) / 60,
        })

    snapshot = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "total_shards": len(manifest["shards"]),
        "in_flight": in_flight,
    }
    out_path.write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    print(f"wrote {out_path}")
    print(f"in-flight shards: {len(in_flight)}")
    for s in in_flight:
        print(f"  {s['shard']}  rows={s['rows']}/{s['expected']}  seeds=[{s['seed_start']},{s['seed_end_exclusive']})  age={s['age_min']:.1f} min")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
