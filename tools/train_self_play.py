from __future__ import annotations

import argparse
import json
import math
import multiprocessing as mp
import queue
import random
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from hsrl.agents.strategic_policy import DEFAULT_POLICY_WEIGHTS, StrategicRecruitPolicy
from hsrl.core.enums import CardType
from hsrl.core.game import Game


INACTIVE_BENCHMARK_PREFIXES = ("EXAMPLE_", "TOKEN_", "BGDUO_")


@dataclass
class CandidateResult:
    generation: int
    candidate_index: int
    weights: dict[str, float]
    games: int = 0
    succeeded: int = 0
    failed: int = 0
    wins: int = 0
    top4: int = 0
    placement_sum: int = 0
    queue_truncations: int = 0
    fitness: float = 0.0
    placements: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def add_success(self, placement: int, queue_truncations: int) -> None:
        self.succeeded += 1
        self.placement_sum += placement
        self.placements.append(placement)
        self.queue_truncations += queue_truncations
        if placement == 1:
            self.wins += 1
        if placement <= 4:
            self.top4 += 1

    def add_failure(self, exc: BaseException) -> None:
        self.failed += 1
        if len(self.errors) < 5:
            self.errors.append(f"{type(exc).__name__}: {exc}")

    def finalize(self) -> None:
        self.games = self.succeeded + self.failed
        if self.succeeded <= 0:
            self.fitness = -10.0 - self.failed
            return
        avg_place = self.placement_sum / self.succeeded
        placement_score = (8.5 - avg_place) / 7.5
        win_rate = self.wins / self.succeeded
        top4_rate = self.top4 / self.succeeded
        truncation_penalty = min(1.0, self.queue_truncations / max(self.succeeded, 1)) * 0.15
        failure_penalty = self.failed * 0.35
        self.fitness = (
            placement_score
            + 0.40 * top4_rate
            + 0.65 * win_rate
            - truncation_penalty
            - failure_penalty
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "generation": self.generation,
            "candidate_index": self.candidate_index,
            "weights": self.weights,
            "games": self.games,
            "succeeded": self.succeeded,
            "failed": self.failed,
            "wins": self.wins,
            "top4": self.top4,
            "avg_placement": self.placement_sum / self.succeeded if self.succeeded else None,
            "win_rate": self.wins / self.succeeded if self.succeeded else 0.0,
            "top4_rate": self.top4 / self.succeeded if self.succeeded else 0.0,
            "queue_truncations": self.queue_truncations,
            "fitness": self.fitness,
            "placements": self.placements,
            "errors": self.errors,
        }


def import_card_registries() -> None:
    import hsrl.cards.anomalies  # noqa: F401
    import hsrl.cards.heroes  # noqa: F401
    import hsrl.cards.minions  # noqa: F401
    import hsrl.cards.rewards  # noqa: F401
    import hsrl.cards.spells  # noqa: F401
    import hsrl.cards.trinkets  # noqa: F401


def load_real_hero_pool() -> list[str]:
    import_card_registries()
    from hsrl.core.card_db import CARDS

    hero_ids = [
        card_id
        for card_id, data in CARDS._cards.items()
        if data.cardtype == CardType.HERO
        and not str(card_id).startswith(INACTIVE_BENCHMARK_PREFIXES)
    ]
    if len(hero_ids) < 8:
        raise RuntimeError(f"Need at least 8 real heroes for self-play, got {len(hero_ids)}")
    return sorted(hero_ids)


def board_size(player: Any) -> int:
    return len(player.get_board_minions())


def is_not_eliminated(player: Any) -> bool:
    return player.health > 0 and not hasattr(player, "_death_order")


def rank_players(game: Game) -> list[tuple[int, Any]]:
    live_players = [
        (index, player)
        for index, player in enumerate(game.players)
        if is_not_eliminated(player)
    ]
    dead_players = [
        (index, player)
        for index, player in enumerate(game.players)
        if not is_not_eliminated(player)
    ]
    live_players.sort(
        key=lambda item: (
            -item[1].health,
            -item[1].tavern_tier,
            -board_size(item[1]),
            item[0],
        )
    )
    dead_players.sort(
        key=lambda item: (
            -getattr(item[1], "_death_order", 0),
            -getattr(item[1], "_death_turn", 0),
            -item[1].health,
            -item[1].tavern_tier,
            -board_size(item[1]),
            item[0],
        )
    )
    return live_players + dead_players


def mutate_weights(
    base: dict[str, float],
    rng: random.Random,
    mutation_scale: float,
) -> dict[str, float]:
    mutated = {}
    for key, value in base.items():
        change = math.exp(rng.gauss(0.0, mutation_scale))
        low, high = (0.60, 1.55) if key == "leveling" else (0.35, 2.50)
        mutated[key] = round(max(low, min(high, value * change)), 4)
    return mutated


def sample_hero_ids(hero_pool: list[str], seed: int) -> list[str]:
    rng = random.Random(seed)
    return rng.sample(hero_pool, 8)


def evaluate_candidate(
    *,
    generation: int,
    candidate_index: int,
    candidate_weights: dict[str, float],
    champion_weights: dict[str, float],
    hero_pool: list[str],
    games: int,
    seed: int,
    max_turns: int,
    apply_anomaly: bool,
    game_timeout_seconds: float,
) -> CandidateResult:
    result = CandidateResult(
        generation=generation,
        candidate_index=candidate_index,
        weights=dict(candidate_weights),
    )

    for game_index in range(games):
        game_seed = seed + generation * 1_000_000 + candidate_index * 10_000 + game_index
        candidate_seat = game_index % 8
        try:
            game_result = evaluate_one_game(
                game_seed=game_seed,
                candidate_seat=candidate_seat,
                candidate_weights=candidate_weights,
                champion_weights=champion_weights,
                hero_pool=hero_pool,
                max_turns=max_turns,
                apply_anomaly=apply_anomaly,
                timeout_seconds=game_timeout_seconds,
            )
            result.add_success(
                placement=int(game_result["placement"]),
                queue_truncations=int(game_result.get("queue_truncations", 0)),
            )
        except BaseException as exc:  # noqa: BLE001
            result.add_failure(exc)
            if len(result.errors) < 5:
                result.errors.append(traceback.format_exc(limit=4))

    result.finalize()
    return result


def run_one_training_game(
    *,
    game_seed: int,
    candidate_seat: int,
    candidate_weights: dict[str, float],
    champion_weights: dict[str, float],
    hero_pool: list[str],
    max_turns: int,
    apply_anomaly: bool,
) -> dict[str, Any]:
    import_card_registries()
    hero_ids = sample_hero_ids(hero_pool, game_seed)
    candidate_policy = StrategicRecruitPolicy(candidate_weights)
    champion_policy = StrategicRecruitPolicy(champion_weights)
    game = Game.create_game(
        hero_ids=hero_ids,
        seed=game_seed,
        apply_anomaly=apply_anomaly,
    )
    for seat, player in enumerate(game.players):
        player.recruit_policy = candidate_policy if seat == candidate_seat else champion_policy
    game.run_full_game(max_turns)
    placements = {
        player_index: place
        for place, (player_index, _player) in enumerate(rank_players(game), start=1)
    }
    return {
        "placement": placements[candidate_seat],
        "queue_truncations": int(getattr(game, "_queue_truncations", 0)),
    }


def _training_game_worker(result_queue: Any, kwargs: dict[str, Any]) -> None:
    try:
        result_queue.put({"type": "result", "result": run_one_training_game(**kwargs)})
    except BaseException as exc:  # noqa: BLE001
        result_queue.put(
            {
                "type": "error",
                "error_type": type(exc).__name__,
                "message": str(exc),
                "traceback": traceback.format_exc(limit=8),
            }
        )


def _candidate_worker(result_queue: Any, kwargs: dict[str, Any]) -> None:
    try:
        result_queue.put({"type": "result", "result": evaluate_candidate(**kwargs).to_dict()})
    except BaseException as exc:  # noqa: BLE001
        result_queue.put(
            {
                "type": "error",
                "error_type": type(exc).__name__,
                "message": str(exc),
                "traceback": traceback.format_exc(limit=8),
            }
        )


def terminate_process(process: mp.Process) -> None:
    if not process.is_alive():
        process.join(timeout=0.2)
        return
    process.terminate()
    process.join(timeout=2.0)
    if process.is_alive() and hasattr(process, "kill"):
        process.kill()
        process.join(timeout=2.0)


def evaluate_one_game(
    *,
    game_seed: int,
    candidate_seat: int,
    candidate_weights: dict[str, float],
    champion_weights: dict[str, float],
    hero_pool: list[str],
    max_turns: int,
    apply_anomaly: bool,
    timeout_seconds: float,
) -> dict[str, Any]:
    kwargs = {
        "game_seed": game_seed,
        "candidate_seat": candidate_seat,
        "candidate_weights": candidate_weights,
        "champion_weights": champion_weights,
        "hero_pool": hero_pool,
        "max_turns": max_turns,
        "apply_anomaly": apply_anomaly,
    }
    if timeout_seconds <= 0:
        return run_one_training_game(**kwargs)

    ctx = mp.get_context("spawn")
    result_queue = ctx.Queue()
    process = ctx.Process(target=_training_game_worker, args=(result_queue, kwargs))
    process.start()
    started = time.perf_counter()
    try:
        while True:
            try:
                event = result_queue.get(timeout=0.25)
            except queue.Empty:
                event = None
            if event is not None:
                terminate_process(process)
                if event.get("type") == "result":
                    return event["result"]
                raise RuntimeError(
                    f"{event.get('error_type', 'Error')}: {event.get('message', '')}"
                )
            if timeout_seconds > 0 and time.perf_counter() - started > timeout_seconds:
                terminate_process(process)
                raise TimeoutError(f"game exceeded {timeout_seconds:.3f}s")
            if not process.is_alive():
                process.join(timeout=0.2)
            raise RuntimeError(f"worker exited without result: exitcode={process.exitcode}")
    finally:
        terminate_process(process)


def timed_out_candidate_result(
    *,
    generation: int,
    candidate_index: int,
    weights: dict[str, float],
    games: int,
    message: str,
) -> dict[str, Any]:
    result = CandidateResult(
        generation=generation,
        candidate_index=candidate_index,
        weights=dict(weights),
    )
    result.failed = games
    result.errors.append(message)
    result.finalize()
    return result.to_dict()


def evaluate_candidate_with_timeout(
    *,
    candidate_timeout_seconds: float,
    **kwargs: Any,
) -> dict[str, Any]:
    if candidate_timeout_seconds <= 0:
        return evaluate_candidate(**kwargs).to_dict()

    ctx = mp.get_context("spawn")
    result_queue = ctx.Queue()
    process = ctx.Process(target=_candidate_worker, args=(result_queue, kwargs))
    process.start()
    started = time.perf_counter()
    try:
        while True:
            try:
                event = result_queue.get(timeout=0.25)
            except queue.Empty:
                event = None
            if event is not None:
                terminate_process(process)
                if event.get("type") == "result":
                    return event["result"]
                return timed_out_candidate_result(
                    generation=kwargs["generation"],
                    candidate_index=kwargs["candidate_index"],
                    weights=kwargs["candidate_weights"],
                    games=kwargs["games"],
                    message=f"{event.get('error_type', 'Error')}: {event.get('message', '')}",
                )
            if time.perf_counter() - started > candidate_timeout_seconds:
                terminate_process(process)
                return timed_out_candidate_result(
                    generation=kwargs["generation"],
                    candidate_index=kwargs["candidate_index"],
                    weights=kwargs["candidate_weights"],
                    games=kwargs["games"],
                    message=f"candidate exceeded {candidate_timeout_seconds:.3f}s",
                )
            if not process.is_alive():
                process.join(timeout=0.2)
                return timed_out_candidate_result(
                    generation=kwargs["generation"],
                    candidate_index=kwargs["candidate_index"],
                    weights=kwargs["candidate_weights"],
                    games=kwargs["games"],
                    message=f"candidate worker exited without result: exitcode={process.exitcode}",
                )
    finally:
        terminate_process(process)


def load_weights(path: Path | None) -> dict[str, float]:
    weights = dict(DEFAULT_POLICY_WEIGHTS)
    if path is None:
        return weights
    loaded = json.loads(path.read_text(encoding="utf-8"))
    loaded_weights = loaded.get("weights", loaded) if isinstance(loaded, dict) else {}
    for key, value in loaded_weights.items():
        if key in weights:
            weights[key] = float(value)
    return weights


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def append_jsonl(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(payload, sort_keys=True) + "\n")


def completed_all_games(row: dict[str, Any], games: int) -> bool:
    return (
        int(row.get("failed", 0) or 0) == 0
        and int(row.get("succeeded", 0) or 0) == games
    )


def choose_validation_promotion(
    *,
    challenger: dict[str, Any],
    incumbent: dict[str, Any],
    games: int,
    min_delta: float,
) -> tuple[bool, str, float]:
    margin = float(challenger["fitness"]) - float(incumbent["fitness"])
    if not completed_all_games(challenger, games):
        return False, "challenger_validation_failed", margin
    if completed_all_games(incumbent, games) and margin < min_delta:
        return False, "challenger_did_not_clear_incumbent", margin
    return True, "validated_challenger", margin


def train(args: argparse.Namespace) -> dict[str, Any]:
    started = time.perf_counter()
    rng = random.Random(args.seed)
    hero_pool = load_real_hero_pool()
    champion_weights = load_weights(args.initial_weights)
    history_path = args.out_dir / "history.jsonl"
    champion_path = args.out_dir / "champion_weights.json"

    all_results: list[dict[str, Any]] = []
    champion_history: list[dict[str, Any]] = []

    for generation in range(args.generations):
        candidates = [dict(champion_weights)]
        while len(candidates) < args.population:
            candidates.append(mutate_weights(champion_weights, rng, args.mutation_scale))

        generation_results = []
        for candidate_index, weights in enumerate(candidates):
            row = evaluate_candidate_with_timeout(
                candidate_timeout_seconds=args.candidate_timeout_seconds,
                generation=generation,
                candidate_index=candidate_index,
                candidate_weights=weights,
                champion_weights=champion_weights,
                hero_pool=hero_pool,
                games=args.games_per_candidate,
                seed=args.seed,
                max_turns=args.max_turns,
                apply_anomaly=args.apply_anomaly,
                game_timeout_seconds=args.game_timeout_seconds,
            )
            generation_results.append(row)
            all_results.append(row)
            append_jsonl(history_path, row)
            print(
                "gen={gen} cand={cand} fitness={fit:.4f} avg_place={avg} "
                "top4={top4:.1%} win={win:.1%} failed={failed}".format(
                    gen=generation,
                    cand=candidate_index,
                    fit=float(row["fitness"]),
                    avg=(
                        f"{row['avg_placement']:.2f}"
                        if row["avg_placement"] is not None
                        else "n/a"
                    ),
                    top4=row["top4_rate"],
                    win=row["win_rate"],
                    failed=row["failed"],
                ),
                flush=True,
            )

        eligible = [
            row for row in generation_results
            if completed_all_games(row, args.games_per_candidate)
        ]
        if not eligible:
            eligible = [generation_results[0]]
        best = max(eligible, key=lambda row: row["fitness"])
        validation_row = None
        incumbent_validation_row = None
        promotion_reason = "incumbent"
        if best["candidate_index"] != 0 and args.validation_games > 0:
            validation_seed = args.seed + 500_000_000
            validation_row = evaluate_candidate_with_timeout(
                candidate_timeout_seconds=args.candidate_timeout_seconds,
                generation=generation,
                candidate_index=best["candidate_index"],
                candidate_weights=best["weights"],
                champion_weights=champion_weights,
                hero_pool=hero_pool,
                games=args.validation_games,
                seed=validation_seed,
                max_turns=args.max_turns,
                apply_anomaly=args.apply_anomaly,
                game_timeout_seconds=args.game_timeout_seconds,
            )
            append_jsonl(
                history_path,
                {**validation_row, "validation": True, "validation_role": "challenger"},
            )
            incumbent_validation_row = evaluate_candidate_with_timeout(
                candidate_timeout_seconds=args.candidate_timeout_seconds,
                generation=generation,
                candidate_index=0,
                candidate_weights=champion_weights,
                champion_weights=champion_weights,
                hero_pool=hero_pool,
                games=args.validation_games,
                seed=validation_seed,
                max_turns=args.max_turns,
                apply_anomaly=args.apply_anomaly,
                game_timeout_seconds=args.game_timeout_seconds,
            )
            append_jsonl(
                history_path,
                {**incumbent_validation_row, "validation": True, "validation_role": "incumbent"},
            )
            should_promote, promotion_reason, challenger_margin = choose_validation_promotion(
                challenger=validation_row,
                incumbent=incumbent_validation_row,
                games=args.validation_games,
                min_delta=args.promotion_min_delta,
            )
            if not should_promote:
                best = generation_results[0]
            print(
                "validation gen={gen} cand={cand} challenger={challenger:.4f} "
                "incumbent={incumbent:.4f} margin={margin:.4f} decision={decision}".format(
                    gen=generation,
                    cand=validation_row["candidate_index"],
                    challenger=float(validation_row["fitness"]),
                    incumbent=float(incumbent_validation_row["fitness"]),
                    margin=challenger_margin,
                    decision=promotion_reason,
                ),
                flush=True,
            )
        elif best["candidate_index"] != 0:
            promotion_reason = "training_sample_only"
        if best["candidate_index"] != 0:
            champion_weights = dict(best["weights"])
        champion_row = {
            "generation": generation,
            "promoted_candidate": best["candidate_index"],
            "promotion_reason": promotion_reason,
            "fitness": best["fitness"],
            "avg_placement": best["avg_placement"],
            "top4_rate": best["top4_rate"],
            "win_rate": best["win_rate"],
            "weights": champion_weights,
            "validation": validation_row,
            "incumbent_validation": incumbent_validation_row,
        }
        champion_history.append(champion_row)
        write_json(
            champion_path,
            {
                "schema_version": 1,
                "source": "self_play_evolution",
                "updated_at_generation": generation,
                "weights": champion_weights,
                "champion": champion_row,
            },
        )

    summary = {
        "schema_version": 1,
        "kind": "strategic_policy_self_play_training",
        "config": {
            "generations": args.generations,
            "population": args.population,
            "games_per_candidate": args.games_per_candidate,
            "validation_games": args.validation_games,
            "max_turns": args.max_turns,
            "seed": args.seed,
            "mutation_scale": args.mutation_scale,
            "promotion_min_delta": args.promotion_min_delta,
            "apply_anomaly": args.apply_anomaly,
            "game_timeout_seconds": args.game_timeout_seconds,
            "candidate_timeout_seconds": args.candidate_timeout_seconds,
            "hero_pool_size": len(hero_pool),
        },
        "totals": {
            "evaluations": len(all_results),
            "games": sum(int(row["games"]) for row in all_results),
            "succeeded": sum(int(row["succeeded"]) for row in all_results),
            "failed": sum(int(row["failed"]) for row in all_results),
            "wall_seconds": time.perf_counter() - started,
        },
        "champion_weights": champion_weights,
        "champion_history": champion_history,
        "results": all_results,
        "paths": {
            "history": str(history_path),
            "champion_weights": str(champion_path),
        },
    }
    write_json(args.out_dir / "summary.json", summary)
    return summary


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def parse_args() -> argparse.Namespace:
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    parser = argparse.ArgumentParser(
        description="Train StrategicRecruitPolicy weights with simulator self-play.",
    )
    parser.add_argument("--generations", type=positive_int, default=4)
    parser.add_argument("--population", type=positive_int, default=8)
    parser.add_argument("--games-per-candidate", type=positive_int, default=8)
    parser.add_argument("--validation-games", type=int, default=4)
    parser.add_argument("--max-turns", type=positive_int, default=20)
    parser.add_argument("--seed", type=int, default=20260616)
    parser.add_argument("--mutation-scale", type=float, default=0.12)
    parser.add_argument(
        "--promotion-min-delta",
        type=float,
        default=0.0,
        help="Minimum validation fitness margin required before a challenger replaces the incumbent.",
    )
    parser.add_argument(
        "--game-timeout-seconds",
        type=float,
        default=0.0,
        help="Optional per-game timeout. Safer but slower because it starts each game in a worker process.",
    )
    parser.add_argument(
        "--candidate-timeout-seconds",
        type=float,
        default=120.0,
        help="Timeout for each candidate evaluation. Keeps training moving if a candidate stalls.",
    )
    parser.add_argument("--initial-weights", type=Path, default=None)
    parser.add_argument("--out-dir", type=Path, default=Path("benchmark_runs") / f"self-play-{timestamp}")
    parser.add_argument("--apply-anomaly", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.game_timeout_seconds < 0:
        raise SystemExit("--game-timeout-seconds must be zero or greater")
    if args.candidate_timeout_seconds < 0:
        raise SystemExit("--candidate-timeout-seconds must be zero or greater")
    if args.validation_games < 0:
        raise SystemExit("--validation-games must be zero or greater")
    if args.promotion_min_delta < 0:
        raise SystemExit("--promotion-min-delta must be zero or greater")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    summary = train(args)
    print(f"wrote {args.out_dir / 'summary.json'}", flush=True)
    print(f"wrote {args.out_dir / 'champion_weights.json'}", flush=True)
    print(
        f"evaluations={summary['totals']['evaluations']} "
        f"games={summary['totals']['games']} failed={summary['totals']['failed']} "
        f"wall={summary['totals']['wall_seconds']:.1f}s",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
