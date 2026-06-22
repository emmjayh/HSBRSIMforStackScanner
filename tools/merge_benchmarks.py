from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from run_benchmark import BenchmarkStats, CompositionStats, DecisionStats, HeroStats, benchmark_metadata, render_html


def summary_path(path: Path) -> Path:
    return path / "summary.json" if path.is_dir() else path


def add_hero_row(stats: BenchmarkStats, row: dict[str, Any]) -> None:
    hero_id = row["hero_id"]
    hero = stats.hero_stats.setdefault(hero_id, HeroStats(hero_id=hero_id))
    hero.name = row["name"]
    hero.games += int(row["games"])
    hero.wins += int(row["wins"])
    hero.top4 += int(row["top4"])
    hero.total_placement += int(round(row.get("total_placement", row["avg_placement"] * row["games"])))
    hero.total_health += int(round(row.get("total_health", row["avg_health"] * row["games"])))
    hero.total_tier += int(round(row.get("total_tier", row["avg_tier"] * row["games"])))
    for place, count in row["placements"].items():
        hero.placement_counts[int(place)] += int(count)


def add_composition_row(stats: BenchmarkStats, row: dict[str, Any]) -> None:
    key = row["key"]
    composition = stats.composition_stats.setdefault(key, CompositionStats(key=key))
    composition.label = row.get("label", composition.label or key)
    composition.games += int(row["games"])
    composition.wins += int(row["wins"])
    composition.top4 += int(row["top4"])
    composition.total_placement += int(
        round(row.get("total_placement", row["avg_placement"] * row["games"]))
    )
    composition.total_board_size += int(
        round(row.get("total_board_size", row["avg_board_size"] * row["games"]))
    )
    for place, count in row["placements"].items():
        composition.placement_counts[int(place)] += int(count)
    for hero_id, count in row.get("hero_counts", {}).items():
        composition.hero_counts[str(hero_id)] += int(count)
    for tribe, count in row.get("tribe_counts", {}).items():
        composition.tribe_counts[str(tribe)] += int(count)


def add_decision_summary(stats: BenchmarkStats, decisions: dict[str, Any]) -> None:
    if not decisions:
        return

    target: DecisionStats = stats.decision_stats
    target.players += int(decisions.get("players", 0))
    target.total_gold_spent += int(round(decisions.get("total_gold_spent", 0)))
    target.total_gold_gained += int(round(decisions.get("total_gold_gained", 0)))
    target.action_counts.update(
        Counter({str(name): int(count) for name, count in decisions.get("actions", {}).items()})
    )

    for row in decisions.get("turns", []):
        turn = str(row["turn"])
        target.turn_player_counts[turn] += int(row.get("players_with_actions", 0))
        target.turn_action_counts.setdefault(turn, Counter()).update(
            Counter({str(name): int(count) for name, count in row.get("actions", {}).items()})
        )

    for row in decisions.get("upgrade_curve", []):
        tier = str(row["tier"])
        target.upgrade_turn_counts.setdefault(tier, Counter()).update(
            Counter({str(turn): int(count) for turn, count in row.get("turn_counts", {}).items()})
        )

    for row in decisions.get("by_placement", []):
        placement = int(row["placement"])
        players = int(row.get("players", 0))
        target.placement_player_counts[placement] += players
        target.placement_gold_spent[placement] += int(round(row.get("avg_gold_spent", 0.0) * players))
        target.placement_action_counts.setdefault(placement, Counter()).update(
            Counter({str(name): int(count) for name, count in row.get("actions", {}).items()})
        )


def merge_summaries(paths: list[Path], slow_limit: int, out_dir: Path | None = None) -> dict[str, Any]:
    loaded = []
    for path in paths:
        with summary_path(path).open("r", encoding="utf-8") as handle:
            loaded.append(json.load(handle))
    if not loaded:
        raise ValueError("No summary files supplied")

    expected = sum(int(summary["totals"]["expected_games"]) for summary in loaded)
    stats = BenchmarkStats(expected_games=expected, slow_limit=slow_limit)
    wall_seconds = 0.0

    for summary in loaded:
        totals = summary["totals"]
        stats.succeeded += int(totals["succeeded"])
        stats.failed += int(totals["failed"])
        stats.timed_out += int(totals["timed_out"])
        stats.worker_crashes += int(totals["worker_crashes"])
        stats.queue_truncations += int(totals.get("queue_truncations", 0))
        stats.games_with_queue_truncation += int(totals.get("games_with_queue_truncation", 0))
        stats.total_game_seconds += float(
            totals.get("total_game_seconds", totals["avg_game_seconds"] * totals["succeeded"])
        )
        wall_seconds += float(totals["wall_seconds"])
        stats.turn_counts.update(Counter({int(k): int(v) for k, v in summary["turn_counts"].items()}))
        stats.survivor_counts.update(Counter({int(k): int(v) for k, v in summary["survivor_counts"].items()}))
        stats.error_signatures.update(summary.get("error_signatures", {}))
        stats.error_examples.extend(summary.get("error_examples", [])[: max(0, 50 - len(stats.error_examples))])
        for row in summary["heroes"]:
            add_hero_row(stats, row)
        for row in summary.get("compositions", []):
            add_composition_row(stats, row)
        add_decision_summary(stats, summary.get("decisions", {}))
        for row in summary.get("slow_games", []):
            stats.slow_games.append((float(row["seconds"]), row))

    stats.slow_games = sorted(stats.slow_games, key=lambda x: x[0], reverse=True)[:slow_limit]
    first_config = loaded[0]["config"]
    real_only = all(bool(summary.get("config", {}).get("real_only", False)) for summary in loaded)
    excluded_hero_pool_ids = sorted(
        {
            str(card_id)
            for summary in loaded
            for card_id in summary.get("config", {}).get("excluded_hero_pool_ids", [])
        }
    )
    hero_pool_size = max(
        int(summary.get("config", {}).get("hero_pool_size", 0) or 0)
        for summary in loaded
    )
    hero_pool_source_size = max(
        int(summary.get("config", {}).get("hero_pool_source_size", 0) or 0)
        for summary in loaded
    )
    any_decisions_recorded = any(
        bool(summary.get("config", {}).get("record_decisions", True))
        for summary in loaded
    )
    policies = {
        str(summary.get("config", {}).get("policy", "strategic"))
        for summary in loaded
    }
    args = SimpleNamespace(
        games=expected,
        seed_start=min(summary["config"]["seed_start"] for summary in loaded),
        max_turns=first_config.get("max_turns", 50),
        workers=sum(summary["config"].get("workers", 0) for summary in loaded),
        game_timeout_seconds=max(
            float(summary.get("config", {}).get("game_timeout_seconds", 0) or 0)
            for summary in loaded
        ),
        no_anomaly=not first_config.get("apply_anomaly", True),
        include_board_cards=any(
            bool(summary.get("config", {}).get("include_board_cards", False))
            for summary in loaded
        ),
        no_decisions=not any_decisions_recorded,
        hero_ids=first_config.get("hero_ids", []),
        hero_selection="merged",
        hero_pool=[""] * hero_pool_size,
        hero_pool_source_size=hero_pool_source_size,
        real_only=real_only,
        excluded_hero_pool_ids=excluded_hero_pool_ids,
        hero_pool_file=None,
        policy=next(iter(policies)) if len(policies) == 1 else "mixed",
        out_dir=out_dir or "",
        resume=False,
    )
    summary = stats.to_dict(args, wall_seconds)
    summary["metadata"] = benchmark_metadata(args, wall_seconds, "merge")
    summary["metadata"]["input_count"] = len(loaded)
    summary["metadata"]["input_summaries"] = [str(summary_path(path)) for path in paths]
    summary["metadata"]["input_metadata"] = [item.get("metadata", {}) for item in loaded]
    summary["config"]["seed_end_exclusive"] = max(
        item["config"]["seed_end_exclusive"] for item in loaded
    )
    summary["config"]["input_summaries"] = [str(summary_path(path)) for path in paths]
    return summary


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Merge HSBRSIM benchmark summary.json files.")
    parser.add_argument("inputs", type=Path, nargs="+", help="summary.json files or run directories")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--slow-limit", type=int, default=25)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary = merge_summaries(args.inputs, args.slow_limit, args.out_dir)
    summary_path_out = args.out_dir / "summary.json"
    html_path = args.out_dir / "index.html"
    summary_path_out.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    html_path.write_text(render_html(summary), encoding="utf-8")
    print(f"wrote {summary_path_out}")
    print(f"wrote {html_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
