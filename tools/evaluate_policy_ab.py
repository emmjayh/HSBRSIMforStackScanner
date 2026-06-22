from __future__ import annotations

import argparse
import html
import json
import multiprocessing as mp
import queue as queue_module
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hsrl.agents.strategic_policy import DEFAULT_POLICY_WEIGHTS, StrategicRecruitPolicy
from hsrl.core.enums import GameTag, Race
from hsrl.core.game import Game
from tools.train_self_play import import_card_registries, load_real_hero_pool, rank_players, sample_hero_ids


@dataclass
class PolicyConfig:
    label: str
    policy: str
    weights: dict[str, float] | None = None
    weights_file: str | None = None


@dataclass
class PolicyStats:
    label: str
    player_samples: int = 0
    wins: int = 0
    top4: int = 0
    placement_sum: int = 0
    health_sum: int = 0
    tier_sum: int = 0
    board_size_sum: int = 0
    queue_truncations: int = 0
    placements: Counter = field(default_factory=Counter)
    hero_samples: Counter = field(default_factory=Counter)
    hero_placement_sum: Counter = field(default_factory=Counter)
    top_attack_minions: list[dict[str, Any]] = field(default_factory=list)
    top_health_minions: list[dict[str, Any]] = field(default_factory=list)
    top_stat_minions: list[dict[str, Any]] = field(default_factory=list)

    def add_player(
        self,
        row: dict[str, Any],
        hero_id: str,
        placement: int,
        queue_truncations: int,
        seed: int,
        mirror_index: int,
    ) -> None:
        board_size = int(row.get("board_size", 0) or 0)
        self.player_samples += 1
        self.placement_sum += placement
        self.health_sum += int(row.get("health", 0) or 0)
        self.tier_sum += int(row.get("tier", 0) or 0)
        self.board_size_sum += board_size
        self.queue_truncations += queue_truncations
        self.placements[str(placement)] += 1
        self.hero_samples[hero_id] += 1
        self.hero_placement_sum[hero_id] += placement
        if placement == 1:
            self.wins += 1
        if placement <= 4:
            self.top4 += 1
        for minion in row.get("final_board", []):
            enriched = {
                **minion,
                "policy": self.label,
                "seed": seed,
                "mirror_index": mirror_index,
                "seat": row.get("seat"),
                "hero_id": hero_id,
                "placement": placement,
            }
            self._keep_top(self.top_attack_minions, enriched, "atk")
            self._keep_top(self.top_health_minions, enriched, "health")
            self._keep_top(self.top_stat_minions, enriched, "stats")

    def _keep_top(self, rows: list[dict[str, Any]], minion: dict[str, Any], key: str, limit: int = 20) -> None:
        rows.append(minion)
        rows.sort(
            key=lambda row: (
                int(row.get(key, 0) or 0),
                int(row.get("stats", 0) or 0),
                -int(row.get("placement", 99) or 99),
                str(row.get("name", "")),
            ),
            reverse=True,
        )
        del rows[limit:]

    def to_dict(self) -> dict[str, Any]:
        samples = max(self.player_samples, 1)
        avg_placement = self.placement_sum / samples
        top_heroes = []
        for hero_id, count in self.hero_samples.most_common(12):
            top_heroes.append(
                {
                    "hero_id": hero_id,
                    "samples": count,
                    "avg_placement": self.hero_placement_sum[hero_id] / count,
                }
            )
        return {
            "label": self.label,
            "player_samples": self.player_samples,
            "avg_placement": avg_placement,
            "win_rate": self.wins / samples,
            "top4_rate": self.top4 / samples,
            "avg_health": self.health_sum / samples,
            "avg_tier": self.tier_sum / samples,
            "avg_board_size": self.board_size_sum / samples,
            "queue_truncations": self.queue_truncations,
            "fitness": policy_fitness(avg_placement, self.wins / samples, self.top4 / samples, self.queue_truncations, samples),
            "placements": dict(sorted(self.placements.items(), key=lambda item: int(item[0]))),
            "top_heroes": top_heroes,
            "largest_minions": {
                "attack": self.top_attack_minions,
                "health": self.top_health_minions,
                "stats": self.top_stat_minions,
            },
        }


def policy_fitness(
    avg_placement: float,
    win_rate: float,
    top4_rate: float,
    queue_truncations: int,
    samples: int,
) -> float:
    placement_score = (8.5 - avg_placement) / 7.5
    truncation_penalty = min(1.0, queue_truncations / max(samples, 1)) * 0.15
    return placement_score + 0.40 * top4_rate + 0.65 * win_rate - truncation_penalty


def load_weights(path: Path | None) -> dict[str, float] | None:
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    loaded = payload.get("weights", payload) if isinstance(payload, dict) else {}
    weights = dict(DEFAULT_POLICY_WEIGHTS)
    for key, value in loaded.items():
        if key in weights:
            weights[key] = float(value)
    return weights


def build_policy(config: PolicyConfig) -> StrategicRecruitPolicy:
    if config.policy == "strategic":
        return StrategicRecruitPolicy(config.weights)
    if config.policy == "smart":
        from hsrl.agents.smart_strategic_policy import SmartStrategicPolicy

        return SmartStrategicPolicy(config.weights or {})
    raise ValueError(f"unknown policy: {config.policy}")


def assignment_for_seat(
    seat: int,
    game_index: int,
    mirror_index: int,
    configs: list[PolicyConfig],
) -> PolicyConfig:
    offset = game_index + mirror_index
    return configs[(seat + offset) % len(configs)]


def summarize_traces(
    game: Game,
    seed: int,
    assignments: list[str],
    placements: dict[int, int],
) -> list[dict[str, Any]]:
    rows = []
    for trace in list(getattr(game, "_policy_decision_traces", []) or []):
        player_index = int(trace.get("player_index", -1))
        row = dict(trace)
        row["seed"] = seed
        row["assigned_policy"] = assignments[player_index] if 0 <= player_index < len(assignments) else None
        row["placement"] = placements.get(player_index)
        rows.append(row)
    return rows


def minion_summary(minion: Any, position: int) -> dict[str, Any]:
    race = getattr(minion, "race", None)
    if not isinstance(race, Race):
        try:
            race = Race(minion.get_tag(GameTag.RACE, Race.NONE))
        except ValueError:
            race = Race.NONE
    atk = int(getattr(minion, "atk", minion.get_tag(GameTag.ATK, 0)) or 0)
    health = int(getattr(minion, "health", minion.get_tag(GameTag.HEALTH, 0)) or 0)
    keyword_tags = (
        GameTag.TAUNT,
        GameTag.DIVINE_SHIELD,
        GameTag.VENOMOUS,
        GameTag.POISONOUS,
        GameTag.REBORN,
        GameTag.WINDFURY,
        GameTag.MEGA_WINDFURY,
        GameTag.CLEAVE,
        GameTag.DEATHRATTLE,
        GameTag.BATTLECRY,
        GameTag.MAGNETIC,
    )
    return {
        "position": position,
        "card_id": minion.get_tag(GameTag.CARD_ID, ""),
        "name": minion.get_tag(GameTag.NAME, minion.get_tag(GameTag.CARD_ID, "")),
        "tier": int(getattr(minion, "tech_level", minion.get_tag(GameTag.TECH_LEVEL, 0)) or 0),
        "race": race.name.lower() if race not in (Race.INVALID, Race.NONE) else None,
        "atk": atk,
        "health": health,
        "stats": atk + health,
        "golden": bool(minion.get_tag(GameTag.GOLDEN, False)),
        "keywords": [tag.name.lower() for tag in keyword_tags if minion.has_tag(tag)],
    }


def shell_arg(value: Any) -> str:
    raw = str(value)
    if raw and all(ch.isalnum() or ch in "._:/\\-=+" for ch in raw):
        return raw
    return "'" + raw.replace("'", "''") + "'"


def inspection_command(
    row: dict[str, Any],
    args: argparse.Namespace,
    configs: list[PolicyConfig],
) -> dict[str, Any]:
    seed = int(row.get("seed", args.seed_start) or args.seed_start)
    mirror_index = int(row.get("mirror_index", 0) or 0)
    game_index = seed - int(args.seed_start)
    seat = row.get("seat")
    card_id = str(row.get("card_id") or "card")
    out_dir = Path("benchmark_runs") / f"inspect-seed-{seed}-m{mirror_index}-seat{seat or 'x'}-{card_id}"
    parts: list[Any] = [
        ".\\.venv\\Scripts\\python.exe",
        "-B",
        "tools\\inspect_policy_game.py",
        "--seed",
        seed,
        "--seed-start",
        args.seed_start,
        "--game-index",
        game_index,
        "--mirror-index",
        mirror_index,
        "--policy-a",
        configs[0].policy,
        "--policy-b",
        configs[1].policy,
        "--label-a",
        configs[0].label,
        "--label-b",
        configs[1].label,
        "--max-turns",
        args.max_turns,
        "--focus-card-id",
        card_id,
        "--out-dir",
        str(out_dir),
    ]
    if configs[0].weights_file:
        parts.extend(["--weights-a", configs[0].weights_file])
    if configs[1].weights_file:
        parts.extend(["--weights-b", configs[1].weights_file])
    if args.apply_anomaly:
        parts.append("--apply-anomaly")
    if seat is not None:
        parts.extend(["--focus-seat", seat])
    return {
        "game_index": game_index,
        "out_dir": str(out_dir),
        "command": " ".join(shell_arg(part) for part in parts),
    }


def run_one_game(
    *,
    seed: int,
    game_index: int,
    mirror_index: int,
    hero_pool: list[str],
    configs: list[PolicyConfig],
    max_turns: int,
    apply_anomaly: bool,
    trace: bool,
    trace_limit: int,
) -> dict[str, Any]:
    import_card_registries()
    hero_ids = sample_hero_ids(hero_pool, seed)
    game = Game.create_game(hero_ids=hero_ids, seed=seed, apply_anomaly=apply_anomaly)
    assigned_configs = [
        assignment_for_seat(seat, game_index, mirror_index, configs)
        for seat in range(len(game.players))
    ]
    for player, config in zip(game.players, assigned_configs):
        player.recruit_policy = build_policy(config)

    if trace:
        game._policy_trace_enabled = True
        game._policy_trace_limit = trace_limit

    started = time.perf_counter()
    game.run_full_game(max_turns)
    seconds = time.perf_counter() - started
    placements = {
        player_index: place
        for place, (player_index, _player) in enumerate(rank_players(game), start=1)
    }
    assignment_labels = [config.label for config in assigned_configs]

    players = []
    for index, player in enumerate(game.players):
        players.append(
            {
                "seat": index + 1,
                "hero_id": hero_ids[index],
                "policy": assignment_labels[index],
                "placement": placements[index],
                "health": int(player.health),
                "tier": int(player.tavern_tier),
                "board_size": len(player.get_board_minions()),
                "final_board": [
                    minion_summary(minion, position)
                    for position, minion in enumerate(player.get_board_minions())
                ],
            }
        )

    return {
        "seed": seed,
        "mirror_index": mirror_index,
        "seconds": seconds,
        "turn": int(game.turn),
        "hero_ids": hero_ids,
        "assignments": assignment_labels,
        "queue_truncations": int(getattr(game, "_queue_truncations", 0)),
        "trace_truncated": int(getattr(game, "_policy_trace_truncated", 0) or 0),
        "players": players,
        "traces": summarize_traces(game, seed, assignment_labels, placements) if trace else [],
    }


def terminate_process(process: mp.Process) -> None:
    if not process.is_alive():
        process.join(timeout=0.2)
        return
    process.terminate()
    process.join(timeout=2.0)
    if process.is_alive() and hasattr(process, "kill"):
        process.kill()
        process.join(timeout=2.0)


def _run_one_game_worker(result_queue: Any, kwargs: dict[str, Any]) -> None:
    try:
        result_queue.put({"type": "result", "result": run_one_game(**kwargs)})
    except BaseException as exc:  # noqa: BLE001
        result_queue.put(
            {
                "type": "error",
                "error_type": type(exc).__name__,
                "message": str(exc),
                "seed": kwargs.get("seed"),
                "mirror_index": kwargs.get("mirror_index"),
            }
        )


def run_one_game_with_timeout(timeout_seconds: float, **kwargs: Any) -> dict[str, Any]:
    if timeout_seconds <= 0:
        return run_one_game(**kwargs)

    ctx = mp.get_context("spawn")
    result_queue = ctx.Queue(maxsize=1)
    process = ctx.Process(target=_run_one_game_worker, args=(result_queue, kwargs))
    process.start()
    try:
        try:
            event = result_queue.get(timeout=timeout_seconds)
        except queue_module.Empty:
            return {
                "seed": kwargs.get("seed"),
                "mirror_index": kwargs.get("mirror_index"),
                "error": True,
                "error_type": "TimeoutError",
                "message": f"game exceeded {timeout_seconds:.1f}s",
            }
        if event.get("type") == "result":
            return event["result"]
        return {
            "seed": kwargs.get("seed"),
            "mirror_index": kwargs.get("mirror_index"),
            "error": True,
            "error_type": event.get("error_type", "WorkerError"),
            "message": event.get("message", "worker failed"),
        }
    finally:
        terminate_process(process)


def summarize_results(
    results: list[dict[str, Any]],
    configs: list[PolicyConfig],
    started: float,
    args: argparse.Namespace,
) -> dict[str, Any]:
    stats = {config.label: PolicyStats(config.label) for config in configs}
    trace_rows = []
    per_seed_rows = []
    errors = []

    for result in results:
        if result.get("error"):
            errors.append(result)
            continue
        queue_truncations = int(result.get("queue_truncations", 0) or 0)
        per_seed_counts: dict[str, list[int]] = defaultdict(list)
        for row in result["players"]:
            label = row["policy"]
            stats[label].add_player(
                row=row,
                hero_id=row["hero_id"],
                placement=int(row["placement"]),
                queue_truncations=queue_truncations,
                seed=int(result["seed"]),
                mirror_index=int(result["mirror_index"]),
            )
            per_seed_counts[label].append(int(row["placement"]))
        per_seed_rows.append(
            {
                "seed": result["seed"],
                "mirror_index": result["mirror_index"],
                "avg_placement_by_policy": {
                    label: sum(values) / len(values)
                    for label, values in sorted(per_seed_counts.items())
                    if values
                },
            }
        )
        trace_rows.extend(result.get("traces", []))

    policy_rows = [stats[config.label].to_dict() for config in configs]
    best = min(policy_rows, key=lambda row: (row["avg_placement"], -row["win_rate"]))
    base = policy_rows[0] if policy_rows else None
    for row in policy_rows:
        if base is not None:
            row["delta_avg_placement_vs_first"] = row["avg_placement"] - base["avg_placement"]
            row["delta_fitness_vs_first"] = row["fitness"] - base["fitness"]
        for largest_rows in row.get("largest_minions", {}).values():
            for minion in largest_rows:
                minion["game_index"] = int(minion.get("seed", args.seed_start) or args.seed_start) - int(args.seed_start)
                minion["inspection"] = inspection_command(minion, args, configs)

    return {
        "schema_version": 1,
        "kind": "policy_ab_evaluation",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "config": {
            "games": args.games,
            "mirror": args.mirror,
            "actual_game_runs": len(results),
            "seed_start": args.seed_start,
            "max_turns": args.max_turns,
            "max_wall_seconds": args.max_wall_seconds,
            "game_timeout_seconds": args.game_timeout_seconds,
            "apply_anomaly": args.apply_anomaly,
            "trace_games": args.trace_games,
            "trace_limit": args.trace_limit,
            "policies": [
                {
                    "label": config.label,
                    "policy": config.policy,
                    "weights_file": config.weights_file,
                    "weights": config.weights,
                }
                for config in configs
            ],
        },
        "totals": {
            "wall_seconds": time.perf_counter() - started,
            "errors": len(errors),
            "trace_rows": len(trace_rows),
            "stopped_early": bool(getattr(args, "_stopped_early", False)),
            "stop_reason": getattr(args, "_stop_reason", None),
        },
        "winner": best["label"] if policy_rows else None,
        "policies": policy_rows,
        "per_seed": per_seed_rows,
        "errors": errors[:20],
        "trace_samples": trace_rows[: args.trace_limit],
    }


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def render_html(summary: dict[str, Any]) -> str:
    def e(value: Any) -> str:
        return html.escape(str(value))

    policy_rows = []
    for row in summary.get("policies", []):
        policy_rows.append(
            "<tr>"
            f"<td>{e(row['label'])}</td>"
            f"<td>{row['player_samples']}</td>"
            f"<td>{row['avg_placement']:.3f}</td>"
            f"<td>{row['top4_rate']:.1%}</td>"
            f"<td>{row['win_rate']:.1%}</td>"
            f"<td>{row['fitness']:.4f}</td>"
            f"<td>{row.get('delta_avg_placement_vs_first', 0.0):+.3f}</td>"
            "</tr>"
        )
    trace_rows = []
    for row in summary.get("trace_samples", [])[:100]:
        chosen = row.get("chosen", {})
        entity = chosen.get("entity") if isinstance(chosen, dict) else None
        chosen_text = entity.get("name") if isinstance(entity, dict) else chosen
        trace_rows.append(
            "<tr>"
            f"<td>{row.get('seed')}</td>"
            f"<td>{row.get('turn')}</td>"
            f"<td>{e(row.get('assigned_policy'))}</td>"
            f"<td>{e(row.get('decision'))}</td>"
            f"<td>{e(row.get('reason'))}</td>"
            f"<td>{e(chosen_text)}</td>"
            f"<td>{e(row.get('placement'))}</td>"
            "</tr>"
        )
    if not trace_rows:
        trace_rows.append('<tr><td colspan="7">No trace samples recorded.</td></tr>')

    scaling_rows = []
    seen_scaling = set()
    for policy in summary.get("policies", []):
        largest = policy.get("largest_minions", {})
        for category in ("stats", "attack", "health"):
            for row in largest.get(category, [])[:10]:
                key = (
                    category,
                    row.get("policy"),
                    row.get("seed"),
                    row.get("mirror_index"),
                    row.get("hero_id"),
                    row.get("position"),
                    row.get("card_id"),
                    row.get("atk"),
                    row.get("health"),
                )
                if key in seen_scaling:
                    continue
                seen_scaling.add(key)
                inspection = row.get("inspection", {}) if isinstance(row.get("inspection"), dict) else {}
                scaling_rows.append(
                    "<tr>"
                    f"<td>{e(category)}</td>"
                    f"<td>{e(row.get('policy'))}</td>"
                    f"<td>{e(row.get('seed'))}</td>"
                    f"<td>{e(row.get('mirror_index'))}</td>"
                    f"<td>{e(row.get('seat'))}</td>"
                    f"<td>{e(row.get('placement'))}</td>"
                    f"<td>{e(row.get('hero_id'))}</td>"
                    f"<td>{e(row.get('name'))}</td>"
                    f"<td>{e(row.get('atk'))}</td>"
                    f"<td>{e(row.get('health'))}</td>"
                    f"<td>{e(row.get('stats'))}</td>"
                    f"<td>{e(', '.join(row.get('keywords', [])))}</td>"
                    f"<td><code>{e(inspection.get('command', 'rerun this report to generate an inspect command'))}</code></td>"
                    "</tr>"
                )
    if not scaling_rows:
        scaling_rows.append('<tr><td colspan="13">No final board minion data recorded.</td></tr>')

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Policy A/B Evaluation</title>
  <style>
    body {{ font-family: system-ui, sans-serif; margin: 32px; color: #17202a; }}
    table {{ border-collapse: collapse; width: 100%; margin: 16px 0 28px; }}
    th, td {{ border-bottom: 1px solid #d8dee6; padding: 8px 10px; text-align: left; vertical-align: top; }}
    th {{ background: #f4f7fa; }}
    .note {{ color: #52616f; }}
    code {{ white-space: normal; overflow-wrap: anywhere; }}
  </style>
</head>
<body>
  <h1>Policy A/B Evaluation</h1>
  <p class="note">Winner: <strong>{e(summary.get('winner'))}</strong>. Lower average placement is better.</p>
  <table>
    <thead><tr><th>Policy</th><th>Samples</th><th>Avg Place</th><th>Top 4</th><th>Win</th><th>Fitness</th><th>Delta Place</th></tr></thead>
    <tbody>{''.join(policy_rows)}</tbody>
  </table>
  <h2>Decision Trace Samples</h2>
  <table>
    <thead><tr><th>Seed</th><th>Turn</th><th>Policy</th><th>Decision</th><th>Reason</th><th>Chosen</th><th>Placement</th></tr></thead>
    <tbody>{''.join(trace_rows)}</tbody>
  </table>
  <h2>Largest Final Minions</h2>
  <table>
    <thead><tr><th>Ranked By</th><th>Policy</th><th>Seed</th><th>Mirror</th><th>Seat</th><th>Place</th><th>Hero</th><th>Minion</th><th>Atk</th><th>Health</th><th>Total</th><th>Keywords</th><th>Inspect</th></tr></thead>
    <tbody>{''.join(scaling_rows)}</tbody>
  </table>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    parser = argparse.ArgumentParser(description="Evaluate two recruit policies in matched A/B games.")
    parser.add_argument("--policy-a", choices=["strategic", "smart"], default="strategic")
    parser.add_argument("--policy-b", choices=["strategic", "smart"], default="smart")
    parser.add_argument("--label-a", default=None)
    parser.add_argument("--label-b", default=None)
    parser.add_argument("--weights-a", type=Path, default=None)
    parser.add_argument("--weights-b", type=Path, default=None)
    parser.add_argument("--games", type=int, default=16)
    parser.add_argument("--seed-start", type=int, default=910000)
    parser.add_argument("--max-turns", type=int, default=20)
    parser.add_argument(
        "--max-wall-seconds",
        type=float,
        default=0.0,
        help="Stop after this many wall-clock seconds, then write the partial report.",
    )
    parser.add_argument(
        "--game-timeout-seconds",
        type=float,
        default=60.0,
        help="Per actual game-run timeout. Prevents one pathological seed from holding the full A/B run.",
    )
    parser.add_argument(
        "--checkpoint-every",
        type=int,
        default=100,
        help="Write partial summary/report after this many actual game runs. Use 0 to disable.",
    )
    parser.add_argument("--apply-anomaly", action="store_true")
    parser.add_argument("--mirror", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--trace-games", type=int, default=2)
    parser.add_argument("--trace-limit", type=int, default=500)
    parser.add_argument("--out-dir", type=Path, default=Path("benchmark_runs") / f"policy-ab-{timestamp}")
    return parser.parse_args()


def run_evaluation(args: argparse.Namespace) -> dict[str, Any]:
    if args.games <= 0:
        raise ValueError("--games must be positive")
    import_card_registries()
    hero_pool = load_real_hero_pool()
    configs = [
        PolicyConfig(
            label=args.label_a or args.policy_a,
            policy=args.policy_a,
            weights=load_weights(args.weights_a),
            weights_file=str(args.weights_a) if args.weights_a else None,
        ),
        PolicyConfig(
            label=args.label_b or args.policy_b,
            policy=args.policy_b,
            weights=load_weights(args.weights_b),
            weights_file=str(args.weights_b) if args.weights_b else None,
        ),
    ]
    started = time.perf_counter()
    results = []
    mirror_count = 2 if args.mirror else 1
    stop_requested = False
    for game_index in range(args.games):
        for mirror_index in range(mirror_count):
            seed = args.seed_start + game_index
            trace = game_index < args.trace_games and mirror_index == 0
            try:
                results.append(
                    run_one_game_with_timeout(
                        args.game_timeout_seconds,
                        seed=seed,
                        game_index=game_index,
                        mirror_index=mirror_index,
                        hero_pool=hero_pool,
                        configs=configs,
                        max_turns=args.max_turns,
                        apply_anomaly=args.apply_anomaly,
                        trace=trace,
                        trace_limit=args.trace_limit,
                    )
                )
            except BaseException as exc:  # noqa: BLE001
                results.append(
                    {
                        "seed": seed,
                        "mirror_index": mirror_index,
                        "error": True,
                        "error_type": type(exc).__name__,
                        "message": str(exc),
                    }
                )
            completed = len(results)
            if args.checkpoint_every > 0 and completed % args.checkpoint_every == 0:
                args._stopped_early = False
                args._stop_reason = None
                partial = summarize_results(results, configs, started, args)
                write_json(args.out_dir / "summary.partial.json", partial)
                (args.out_dir / "index.partial.html").write_text(render_html(partial), encoding="utf-8")
            if args.max_wall_seconds > 0 and time.perf_counter() - started >= args.max_wall_seconds:
                stop_requested = True
                break
        if stop_requested:
            break
    args._stopped_early = stop_requested
    args._stop_reason = "max_wall_seconds" if stop_requested else None
    summary = summarize_results(results, configs, started, args)
    write_json(args.out_dir / "summary.json", summary)
    (args.out_dir / "index.html").write_text(render_html(summary), encoding="utf-8")
    return summary


def main() -> int:
    args = parse_args()
    summary = run_evaluation(args)
    print(f"winner={summary.get('winner')}")
    print(f"summary={args.out_dir / 'summary.json'}")
    print(f"report={args.out_dir / 'index.html'}")
    return 0 if not summary.get("errors") else 1


if __name__ == "__main__":
    raise SystemExit(main())
