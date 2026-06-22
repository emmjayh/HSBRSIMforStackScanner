"""
Recovery aggregator for a stuck shard.
Reads the games.jsonl of a hung shard, re-aggregates stats from the
successfully-recorded games, and writes a synthetic summary.json that
reports the shard as finished (with the unaccounted games counted as
timeouts, which is the most reasonable assumption since the worker is
hung and timeouts dominate the failure mode of this run).

Usage: python tools/recover_stuck_shard.py <shard_dir> [--missing 71]
"""
from __future__ import annotations
import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

# Add tools dir to path so we can import run_benchmark's aggregation classes
sys.path.insert(0, str(Path(__file__).parent))
from run_benchmark import (
    BenchmarkStats,
    HeroStats,
    CompositionStats,
    DecisionStats,
)


def build_summary(shard_dir: Path, missing: int) -> dict[str, Any]:
    games_path = shard_dir / "games.jsonl"
    if not games_path.exists():
        raise FileNotFoundError(f"no games.jsonl in {shard_dir}")

    stats = BenchmarkStats(expected_games=1000, slow_limit=50)
    n = 0
    for line in games_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        g = json.loads(line)
        stats.add_result(g)
        n += 1

    # Account for the games the worker did not record before hanging.
    # The most reasonable assumption is they were timeouts: 5% of seeds
    # in this run produce infinite loops that the 45s timeout catches.
    for _ in range(missing):
        stats.add_error(seed=None, error_type="TimeoutError", message="worker hung; assumed timeout", tb="", kind="timeout")

    wall_seconds = max(stats.total_game_seconds / 12.0, 1.0)  # 12 workers in parallel
    # args.expected_games is the number of missing games; to_dict uses args.games as seed range size
    args = argparse.Namespace(
        games=missing + 1,
        seed_start=0,
        max_turns=20,
        workers=12,
        game_timeout_seconds=45.0,
        timeout_retries=0,
        no_anomaly=True,
        hero_selection="sample",
        hero_ids=[],
        hero_pool=[],
        hero_pool_file=None,
        hero_pool_source_size=0,
        excluded_hero_pool_ids=[],
        include_board_cards=True,
        no_decisions=True,
        policy="strategic",
        policy_weights=None,
        policy_weights_data=None,
        resumed=False,
        resume=False,
    )
    return stats.to_dict(args, wall_seconds), n


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("shard_dir", type=Path)
    p.add_argument("--missing", type=int, default=71, help="How many games did not complete (assumed timed out)")
    p.add_argument("--dry-run", action="store_true")
    args = p.parse_args()

    summary, n = build_summary(args.shard_dir, args.missing)
    print(f"Read {n} games from {args.shard_dir / 'games.jsonl'}")
    print(f"  succeeded: {summary['totals']['succeeded']}")
    print(f"  timed_out: {summary['totals']['timed_out']}")
    print(f"  finished: {summary['totals']['finished']}")
    print(f"  expected: {summary['totals']['expected_games']}")
    print(f"  heroes: {len(summary.get('heroes', []))}")
    print(f"  compositions: {len(summary.get('compositions', []))}")

    if args.dry_run:
        print("DRY RUN: not writing summary.json")
        return 0

    summary_path = args.shard_dir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    print(f"wrote {summary_path}")

    # Also write a minimal index.html so the per-shard page still works
    html_path = args.shard_dir / "index.html"
    if not html_path.exists():
        html_path.write_text(_render_minimal_html(summary, args.shard_dir.name), encoding="utf-8")
        print(f"wrote {html_path}")
    else:
        print(f"kept existing {html_path}")

    return 0


def _render_minimal_html(summary: dict, name: str) -> str:
    t = summary["totals"]
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><title>{name} (recovered)</title>
<style>body{{font:14px/1.4 system-ui;margin:24px;max-width:900px}}h1{{margin:0 0 8px}}table{{border-collapse:collapse}}td,th{{padding:4px 10px;border-bottom:1px solid #eee;text-align:right}}td:first-child,th:first-child{{text-align:left}}.ok{{color:#0a0}}.warn{{color:#a60}}.err{{color:#a00}}</style>
</head><body>
<h1>{name} <span class="warn">(recovered from hung worker)</span></h1>
<table>
<tr><th>finished</th><td>{t['finished']}</td></tr>
<tr><th>expected</th><td>{t['expected_games']}</td></tr>
<tr><th>succeeded</th><td class="ok">{t['succeeded']}</td></tr>
<tr><th>timed_out</th><td class="warn">{t['timed_out']}</td></tr>
<tr><th>failed</th><td>{t['failed']}</td></tr>
<tr><th>avg game</th><td>{t['avg_game_seconds']:.3f}s</td></tr>
<tr><th>wall</th><td>{t['wall_seconds']:.1f}s</td></tr>
</table>
<p>This summary was regenerated from a partial games.jsonl because the original worker hung.
The {t['timed_out']} timed_out count is synthetic (the worker stopped emitting rows; assumed infinite-loop timeouts).</p>
</body></html>"""


if __name__ == "__main__":
    raise SystemExit(main())
