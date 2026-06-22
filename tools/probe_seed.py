from __future__ import annotations

import argparse
import faulthandler
import json
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


DEFAULT_HERO_IDS = [
    "BG20_HERO_100",
    "BG20_HERO_101",
    "BG20_HERO_103",
    "EXAMPLE_HERO",
    "EXAMPLE_HERO_FREEZE",
    "EXAMPLE_HERO_COPY",
    "EXAMPLE_HERO_SPELL",
    "EXAMPLE_HERO_AURA",
]


def is_not_eliminated(player) -> bool:
    return player.health > 0 and not hasattr(player, "_death_order")


def import_card_registries() -> None:
    import hsrl.cards.anomalies  # noqa: F401
    import hsrl.cards.heroes  # noqa: F401
    import hsrl.cards.minions  # noqa: F401
    import hsrl.cards.rewards  # noqa: F401
    import hsrl.cards.spells  # noqa: F401
    import hsrl.cards.trinkets  # noqa: F401


def main() -> None:
    parser = argparse.ArgumentParser(description="Run one deterministic HSBRSIM seed.")
    parser.add_argument("seed", type=int)
    parser.add_argument("--max-turns", type=int, default=50)
    parser.add_argument("--trace-after", type=float, default=None)
    parser.add_argument("--turn-progress", action="store_true")
    parser.add_argument("--hero-selection", choices=["fixed", "rotate", "sample"], default="fixed")
    parser.add_argument(
        "--policy",
        choices=["strategic", "smart", "greedy", "undead-focus"],
        default="strategic",
    )
    parser.add_argument("--real-only", action="store_true")
    parser.add_argument("--no-anomaly", action="store_true")
    parser.add_argument("--no-decisions", action="store_true")
    parser.add_argument("--benchmark-summary", action="store_true")
    parser.add_argument("--run-one-game", action="store_true")
    args = parser.parse_args()

    if args.trace_after is not None:
        faulthandler.enable()
        faulthandler.dump_traceback_later(args.trace_after, repeat=True)

    import_card_registries()

    if args.run_one_game:
        from run_benchmark import (
            DEFAULT_HERO_IDS as BENCHMARK_DEFAULT_HERO_IDS,
            load_hero_pool,
            run_one_game,
        )

        hero_pool = load_hero_pool(None, real_only=args.real_only)
        print("run_one_game start", flush=True)
        result = run_one_game(
            args.seed,
            args.hero_selection,
            BENCHMARK_DEFAULT_HERO_IDS,
            hero_pool,
            args.max_turns,
            not args.no_anomaly,
            False,
            not args.no_decisions,
            args.policy,
            None,
            "off",
            None,
            20,
        )
        print("run_one_game done", flush=True)
        if args.trace_after is not None:
            faulthandler.cancel_dump_traceback_later()
        print(json.dumps(result, sort_keys=True))
        return

    from hsrl.core.enums import GameTag, State
    from hsrl.core.game import Game

    started = time.perf_counter()
    hero_ids = DEFAULT_HERO_IDS
    if args.hero_selection != "fixed":
        from run_benchmark import (
            is_real_benchmark_card_id,
            load_registered_hero_ids,
            select_hero_ids,
        )

        hero_pool = load_registered_hero_ids()
        if args.real_only:
            hero_pool = [card_id for card_id in hero_pool if is_real_benchmark_card_id(card_id)]
        hero_ids = select_hero_ids(args.seed, args.hero_selection, DEFAULT_HERO_IDS, hero_pool)

    if args.turn_progress:
        game = Game.create_game(hero_ids, seed=args.seed, apply_anomaly=not args.no_anomaly)
        game.recruit_policy_name = args.policy
        while game.state.name == "RUNNING" and game.turn < args.max_turns:
            turn_started = time.perf_counter()
            print(
                f"before turn={game.turn + 1} "
                f"alive={sum(1 for player in game.players if is_not_eliminated(player))}",
                flush=True,
            )
            game.run_turn()
            print(
                f"after turn={game.turn} seconds={time.perf_counter() - turn_started:.6f} "
                f"alive={sum(1 for player in game.players if is_not_eliminated(player))} "
                f"queue={len(game._action_queue)} "
                f"truncations={game._queue_truncations}",
                flush=True,
            )
            if game._last_queue_truncation is not None:
                print(json.dumps(game._last_queue_truncation, sort_keys=True), flush=True)
            alive = [player for player in game.players if is_not_eliminated(player)]
            if len(alive) <= 1:
                game.state = State.COMPLETE
                break
    else:
        if args.benchmark_summary:
            from run_benchmark import summarize_game

            game = Game.create_game(
                hero_ids,
                seed=args.seed,
                apply_anomaly=not args.no_anomaly,
            )
            print("created", flush=True)
            game.run_full_game(args.max_turns)
            print(f"ran turn={game.turn} state={game.state}", flush=True)
            summarize_game(game, args.seed, 0.0, hero_ids, False, False)
            print("summarized", flush=True)
        else:
            game = Game.run_game(
                hero_ids=hero_ids,
                max_turns=args.max_turns,
                seed=args.seed,
                apply_anomaly=not args.no_anomaly,
            )
    elapsed = time.perf_counter() - started

    if args.trace_after is not None:
        faulthandler.cancel_dump_traceback_later()

    result = {
        "seed": args.seed,
        "seconds": round(elapsed, 6),
        "turn": getattr(game, "turn", None),
        "state": str(getattr(game, "state", None)),
        "survivors": sum(1 for player in game.players if is_not_eliminated(player)),
        "players": [
            {
                "name": player.get_tag(GameTag.NAME, f"Player {index + 1}"),
                "health": player.health,
                "tier": player.tavern_tier,
                "board_size": len(player.get_board_minions()),
                "dead": not is_not_eliminated(player),
            }
            for index, player in enumerate(game.players)
        ],
    }
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
