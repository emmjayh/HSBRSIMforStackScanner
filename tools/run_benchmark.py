from __future__ import annotations

import argparse
import heapq
import html
import json
import multiprocessing as mp
import os
import platform
import queue
import random
import subprocess
import sys
import time
import traceback
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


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

INACTIVE_BENCHMARK_PREFIXES = ("EXAMPLE_", "TOKEN_", "BGDUO_")
MAX_GIT_STATUS_CHARS = 20_000
VALIDATION_MODES = ("off", "end", "turn", "action")


class BenchmarkValidationError(RuntimeError):
    """Raised when runtime benchmark invariant validation finds a bad game."""

    def __init__(
        self,
        seed: int,
        phase: str,
        errors: list[str],
        failure_path: Path | None = None,
    ) -> None:
        self.seed = seed
        self.phase = phase
        self.errors = list(errors)
        self.failure_path = failure_path
        preview = "; ".join(self.errors[:3])
        suffix = f"; failure={failure_path}" if failure_path is not None else ""
        super().__init__(
            f"{len(self.errors)} invariant violation(s) for seed={seed} "
            f"phase={phase}: {preview}{suffix}"
        )


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def git_value(args: list[str]) -> str | None:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=Path.cwd(),
            check=False,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def git_metadata() -> dict[str, Any]:
    commit = git_value(["rev-parse", "HEAD"])
    branch = git_value(["rev-parse", "--abbrev-ref", "HEAD"])
    status = git_value(["status", "--short"])
    status_short = status or ""
    truncated = len(status_short) > MAX_GIT_STATUS_CHARS
    if truncated:
        status_short = status_short[:MAX_GIT_STATUS_CHARS]
    return {
        "commit": commit,
        "branch": branch,
        "dirty": bool(status),
        "status_short": status_short,
        "status_truncated": truncated,
        "available": commit is not None,
    }


def benchmark_metadata(args: argparse.Namespace, wall_seconds: float, run_kind: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "run_kind": run_kind,
        "generated_at": utc_timestamp(),
        "tool": "hsbrsim benchmark",
        "command": sys.argv[:],
        "cwd": str(Path.cwd()),
        "out_dir": str(getattr(args, "out_dir", "")),
        "python": {
            "executable": sys.executable,
            "version": sys.version,
            "implementation": platform.python_implementation(),
        },
        "platform": {
            "system": platform.system(),
            "release": platform.release(),
            "version": platform.version(),
            "machine": platform.machine(),
            "processor": platform.processor(),
        },
        "process": {
            "pid": os.getpid(),
            "cpu_count": os.cpu_count(),
        },
        "environment": {
            "PYTHONHASHSEED": os.environ.get("PYTHONHASHSEED", ""),
            "PYTHONUTF8": os.environ.get("PYTHONUTF8", ""),
        },
        "git": git_metadata(),
        "wall_seconds": wall_seconds,
    }


def wilson_interval(successes: int, total: int, z: float = 1.96) -> tuple[float, float]:
    if total <= 0:
        return 0.0, 0.0

    phat = successes / total
    denom = 1 + z * z / total
    center = (phat + z * z / (2 * total)) / denom
    margin = z * ((phat * (1 - phat) + z * z / (4 * total)) / total) ** 0.5 / denom
    return max(0.0, center - margin), min(1.0, center + margin)


def import_card_registries() -> None:
    import hsrl.cards.anomalies  # noqa: F401
    import hsrl.cards.heroes  # noqa: F401
    import hsrl.cards.minions  # noqa: F401
    import hsrl.cards.rewards  # noqa: F401
    import hsrl.cards.spells  # noqa: F401
    import hsrl.cards.trinkets  # noqa: F401


def load_registered_hero_ids() -> list[str]:
    import_card_registries()

    from hsrl.core.card_db import CARDS
    from hsrl.core.enums import CardType

    hero_ids = [
        card_id
        for card_id, data in CARDS._cards.items()
        if data.cardtype == CardType.HERO
    ]
    return sorted(hero_ids)


def is_real_benchmark_card_id(card_id: str) -> bool:
    return not str(card_id).startswith(INACTIVE_BENCHMARK_PREFIXES)


def inactive_benchmark_ids(card_ids: list[str]) -> list[str]:
    return sorted({card_id for card_id in card_ids if not is_real_benchmark_card_id(card_id)})


def load_hero_pool(path: Path | None, *, real_only: bool = False) -> list[str]:
    if path is None:
        hero_ids = load_registered_hero_ids()
        return [card_id for card_id in hero_ids if is_real_benchmark_card_id(card_id)] if real_only else hero_ids

    text = path.read_text(encoding="utf-8").strip()
    if not text:
        raise ValueError(f"Hero pool file is empty: {path}")

    if text[0] == "[":
        parsed = json.loads(text)
        if not isinstance(parsed, list) or not all(isinstance(item, str) for item in parsed):
            raise ValueError("Hero pool JSON must be an array of card id strings")
        return parsed

    hero_ids = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        hero_ids.extend(part.strip() for part in line.split(",") if part.strip())
    if not hero_ids:
        raise ValueError(f"Hero pool file has no hero ids: {path}")
    return [card_id for card_id in hero_ids if is_real_benchmark_card_id(card_id)] if real_only else hero_ids


def select_hero_ids(
    seed: int,
    selection: str,
    fixed_hero_ids: list[str],
    hero_pool: list[str],
) -> list[str]:
    if selection == "fixed":
        return list(fixed_hero_ids)

    if len(hero_pool) < 8:
        raise ValueError("Hero pool must contain at least 8 hero ids")

    if selection == "rotate":
        offset = (seed * 8) % len(hero_pool)
        return [hero_pool[(offset + index) % len(hero_pool)] for index in range(8)]

    if selection == "sample":
        rng = random.Random(seed)
        return rng.sample(hero_pool, 8)

    raise ValueError(f"Unknown hero selection mode: {selection}")


def _claim_seed(counter: Any, lock: Any, end_seed: int) -> int | None:
    with lock:
        seed = int(counter.value)
        if seed >= end_seed:
            return None
        counter.value = seed + 1
        return seed


def _player_name(player: Any, fallback: str) -> str:
    from hsrl.core.enums import GameTag

    return player.get_tag(GameTag.NAME, fallback)


def _board_size(player: Any) -> int:
    return len(player.get_board_minions())


def shell_arg(value: Any) -> str:
    raw = str(value)
    if raw and all(ch.isalnum() or ch in "._:/\\-=+" for ch in raw):
        return raw
    return "'" + raw.replace("'", "''") + "'"


def _safe_tag(entity: Any, tag: Any, default: Any = None) -> Any:
    if not hasattr(entity, "get_tag"):
        return default
    try:
        return entity.get_tag(tag, default)
    except Exception:  # noqa: BLE001 - diagnostics must not hide the original failure.
        return default


def _json_safe(value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if depth >= 3:
        return repr(value)
    if hasattr(value, "name") and hasattr(value, "value"):
        return str(value.name)
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item, depth + 1) for item in list(value)[:20]]
    if isinstance(value, dict):
        return {
            str(_json_safe(key, depth + 1)): _json_safe(item, depth + 1)
            for key, item in list(value.items())[:20]
        }
    if hasattr(value, "get_tag"):
        return _entity_label(value)
    return repr(value)


def _entity_label(entity: Any) -> str:
    from hsrl.core.enums import GameTag

    card_id = _safe_tag(entity, GameTag.CARD_ID, None)
    name = _safe_tag(entity, GameTag.NAME, None)
    return f"{card_id or name or type(entity).__name__}@{id(entity):x}"


def _entity_snapshot(entity: Any, player_seats: dict[int, int]) -> dict[str, Any]:
    from hsrl.core.enums import GameTag

    controller = getattr(entity, "controller", None)
    zone = getattr(entity, "zone", None)
    cardtype = _safe_tag(entity, GameTag.CARDTYPE, None)
    return {
        "label": _entity_label(entity),
        "entity_id": getattr(entity, "entity_id", None),
        "card_id": _safe_tag(entity, GameTag.CARD_ID, None),
        "name": _safe_tag(entity, GameTag.NAME, None),
        "cardtype": getattr(cardtype, "name", cardtype),
        "zone": getattr(zone, "name", zone),
        "zone_position": getattr(entity, "zone_position", None),
        "controller_seat": player_seats.get(id(controller)),
        "atk": getattr(entity, "atk", None),
        "health": getattr(entity, "health", None),
        "max_health": getattr(entity, "max_health", None),
        "dead": bool(getattr(entity, "dead", False)),
        "golden": bool(_safe_tag(entity, GameTag.GOLDEN, False)),
        "race": getattr(getattr(entity, "race", None), "name", None),
    }


def _player_snapshot(player: Any, index: int, player_seats: dict[int, int]) -> dict[str, Any]:
    zones = {}
    for zone_name in ("board", "hand", "tavern", "graveyard", "secrets"):
        zones[zone_name] = [
            _entity_snapshot(entity, player_seats)
            for entity in list(getattr(player, zone_name, []) or [])
        ]
    return {
        "seat": index + 1,
        "entity_id": getattr(player, "entity_id", None),
        "hero": _entity_label(player),
        "name": _player_name(player, f"Player {index + 1}"),
        "health": getattr(player, "health", None),
        "tavern_tier": getattr(player, "tavern_tier", None),
        "gold": getattr(player, "gold", None),
        "alive": _is_not_eliminated(player),
        "death_turn": getattr(player, "_death_turn", None),
        "death_order": getattr(player, "_death_order", None),
        "zones": zones,
    }


def _action_snapshot(action: Any) -> dict[str, Any]:
    payload = {
        "type": type(action).__name__,
    }
    attrs = getattr(action, "__dict__", None)
    if isinstance(attrs, dict):
        payload["attrs"] = {
            str(key): _json_safe(value)
            for key, value in list(attrs.items())[:20]
        }
    else:
        payload["repr"] = repr(action)
    return payload


def _combat_opponent_snapshot(game: Any, player_seats: dict[int, int]) -> list[dict[str, Any]]:
    rows = []
    opponents = getattr(game, "_current_combat_opponents", {}) or {}
    for player, opponent in opponents.items():
        rows.append(
            {
                "seat": player_seats.get(id(player)),
                "opponent_seat": player_seats.get(id(opponent)),
                "player": _entity_label(player),
                "opponent": _entity_label(opponent) if opponent is not None else None,
            }
        )
    return rows


def _build_validation_failure_payload(
    game: Any,
    *,
    seed: int,
    hero_ids: list[str],
    mode: str,
    phase: str,
    errors: list[str],
) -> dict[str, Any]:
    player_seats = {
        id(player): index + 1
        for index, player in enumerate(getattr(game, "players", []) or [])
    }
    return {
        "schema_version": 1,
        "generated_at": utc_timestamp(),
        "seed": seed,
        "hero_ids": list(hero_ids),
        "validation": {
            "mode": mode,
            "phase": phase,
            "errors": list(errors),
        },
        "game": {
            "turn": getattr(game, "turn", None),
            "state": str(getattr(game, "state", None)),
            "step": str(getattr(game, "step", None)),
            "in_combat": bool(getattr(game, "in_combat", False)),
            "active_player_seat": player_seats.get(id(getattr(game, "active_player", None))),
            "queue_length": len(getattr(game, "_action_queue", []) or []),
            "pending_target_count": len(getattr(game, "_pending_targeted_queue", []) or []),
            "has_pending_choice": getattr(game, "_pending_choice", None) is not None,
            "queue_truncations": int(getattr(game, "_queue_truncations", 0)),
            "last_queue_truncation": getattr(game, "_last_queue_truncation", None),
        },
        "players": [
            _player_snapshot(player, index, player_seats)
            for index, player in enumerate(getattr(game, "players", []) or [])
        ],
        "queues": {
            "action_queue": [
                _action_snapshot(action)
                for action in list(getattr(game, "_action_queue", []) or [])[:50]
            ],
            "pending_targeted_queue": [
                _action_snapshot(action)
                for action in list(getattr(game, "_pending_targeted_queue", []) or [])[:50]
            ],
        },
        "combat": {
            "current_opponents": _combat_opponent_snapshot(game, player_seats),
            "event_log_tail": _json_safe(list(getattr(game, "_combat_event_log", []) or [])[-50:]),
            "death_log": [
                _entity_snapshot(entity, player_seats)
                for entity in list(getattr(game, "_combat_death_log", []) or [])[:50]
            ],
            "summon_log": [
                _entity_snapshot(entity, player_seats)
                for entity in list(getattr(game, "_combat_summon_log", []) or [])[:50]
            ],
        },
    }


def _write_validation_failure(
    payload: dict[str, Any],
    failures_dir: Path | None,
    max_failure_files: int,
) -> Path | None:
    if failures_dir is None or max_failure_files == 0:
        return None

    try:
        failures_dir.mkdir(parents=True, exist_ok=True)
        if max_failure_files > 0:
            current_files = sum(1 for _ in failures_dir.glob("*.json"))
            if current_files >= max_failure_files:
                return None
        seed = payload.get("seed", "unknown")
        turn = payload.get("game", {}).get("turn", "unknown")
        phase = str(payload.get("validation", {}).get("phase", "unknown"))
        safe_phase = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in phase)
        filename = f"validation-seed-{seed}-turn-{turn}-{safe_phase}-{os.getpid()}-{time.time_ns()}.json"
        path = failures_dir / filename
        path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
        return path
    except Exception as exc:  # noqa: BLE001 - validation must still fail if diagnostics fail.
        payload.setdefault("validation", {})["failure_write_error"] = f"{type(exc).__name__}: {exc}"
        return None


def _validate_benchmark_game(
    game: Any,
    *,
    seed: int,
    hero_ids: list[str],
    mode: str,
    phase: str,
    failures_dir: Path | None,
    max_failure_files: int,
) -> None:
    if mode == "off":
        return

    from hsrl.core.invariants import validate_game_integrity

    errors = validate_game_integrity(game)
    if not errors:
        return

    payload = _build_validation_failure_payload(
        game,
        seed=seed,
        hero_ids=hero_ids,
        mode=mode,
        phase=phase,
        errors=errors,
    )
    failure_path = _write_validation_failure(payload, failures_dir, max_failure_files)
    raise BenchmarkValidationError(seed, phase, errors, failure_path)


def _install_benchmark_validation(
    game: Any,
    *,
    seed: int,
    hero_ids: list[str],
    mode: str,
    failures_dir: Path | None,
    max_failure_files: int,
) -> None:
    if mode == "off":
        return

    if mode == "turn":
        original_run_turn = game.run_turn

        def run_turn_with_validation(*args: Any, **kwargs: Any) -> Any:
            result = original_run_turn(*args, **kwargs)
            _validate_benchmark_game(
                game,
                seed=seed,
                hero_ids=hero_ids,
                mode=mode,
                phase="after_turn",
                failures_dir=failures_dir,
                max_failure_files=max_failure_files,
            )
            return result

        game.run_turn = run_turn_with_validation
    elif mode == "action":
        original_resolve_queue = game.resolve_queue

        def resolve_queue_with_validation(*args: Any, **kwargs: Any) -> Any:
            result = original_resolve_queue(*args, **kwargs)
            _validate_benchmark_game(
                game,
                seed=seed,
                hero_ids=hero_ids,
                mode=mode,
                phase="after_resolve_queue",
                failures_dir=failures_dir,
                max_failure_files=max_failure_files,
            )
            return result

        game.resolve_queue = resolve_queue_with_validation


def _validation_exception_fields(exc: BaseException) -> dict[str, Any]:
    if not isinstance(exc, BenchmarkValidationError):
        return {}
    fields: dict[str, Any] = {
        "validation_phase": exc.phase,
        "validation_errors": list(exc.errors),
    }
    if exc.failure_path is not None:
        fields["validation_failure_path"] = str(exc.failure_path)
    return fields


def _validation_event_details(event: dict[str, Any]) -> dict[str, Any]:
    keys = ("validation_phase", "validation_errors", "validation_failure_path")
    return {key: event[key] for key in keys if key in event}


RECORDED_DECISION_EVENTS = {
    "MINION_BOUGHT": "buy_minion",
    "MINION_PLAYED": "play_minion",
    "MINION_SOLD": "sell_minion",
    "TAVERN_REFRESH": "refresh",
    "TAVERN_UPGRADED": "upgrade",
    "TAVERN_SPELL_CAST": "play_spell",
    "HERO_POWER_USED": "hero_power",
    "TRINKET_PURCHASED": "buy_trinket",
    "DISCOVER": "discover",
    "DISCOVER_SPELL": "discover_spell",
}


def _event_player_index(event_name: str, args: tuple[Any, ...], player_indices: dict[int, int]) -> int | None:
    candidates = {
        "MINION_BOUGHT": [1],
        "MINION_PLAYED": [1],
        "MINION_SOLD": [1],
        "TAVERN_REFRESH": [0],
        "TAVERN_UPGRADED": [0],
        "TAVERN_SPELL_CAST": [1],
        "HERO_POWER_USED": [0],
        "TRINKET_PURCHASED": [0],
        "DISCOVER": [0],
        "DISCOVER_SPELL": [0],
        "GOLD_SPENT": [0],
        "GOLD_GAINED": [0],
    }.get(event_name, [])
    for position in candidates:
        if position < len(args) and id(args[position]) in player_indices:
            return player_indices[id(args[position])]
    return None


def attach_decision_recorder(game: Any) -> None:
    player_indices = {id(player): index for index, player in enumerate(game.players)}
    decision_logs = [
        {
            "actions": Counter(),
            "by_turn": {},
            "upgrade_turns": {},
            "gold_spent": 0,
            "gold_gained": 0,
        }
        for _player in game.players
    ]
    original_broadcast = game.broadcast

    def record_event(event_name: str, *args: Any) -> None:
        player_index = _event_player_index(event_name, args, player_indices)
        if player_index is None:
            return

        log = decision_logs[player_index]
        turn = str(max(1, int(getattr(game, "turn", 1) or 1)))
        if event_name == "GOLD_SPENT" and len(args) >= 2:
            log["gold_spent"] += int(args[1] or 0)
            return
        if event_name == "GOLD_GAINED" and len(args) >= 2:
            log["gold_gained"] += int(args[1] or 0)
            return

        action_name = RECORDED_DECISION_EVENTS.get(event_name)
        if action_name is None:
            return
        log["actions"][action_name] += 1
        turn_actions = log["by_turn"].setdefault(turn, Counter())
        turn_actions[action_name] += 1
        if action_name == "upgrade" and len(args) >= 2:
            tier = str(args[1])
            log["upgrade_turns"].setdefault(tier, Counter())[turn] += 1

    def broadcast_with_recording(event_name: str, *args: Any) -> None:
        record_event(event_name, *args)
        original_broadcast(event_name, *args)

    game.broadcast = broadcast_with_recording
    game._benchmark_decision_logs = decision_logs


def summarize_decisions(player: Any) -> dict[str, Any]:
    index = player.game.players.index(player)
    logs = getattr(player.game, "_benchmark_decision_logs", [])
    timer_summaries = list(getattr(player, "_recruit_timer_summaries", []) or [])
    timer_denied_actions: Counter = Counter()
    for timer in timer_summaries:
        timer_denied_actions.update(Counter(timer.get("denied_actions", {})))
    timer_summary = {
        "turns": timer_summaries,
        "exhausted_turns": sum(1 for timer in timer_summaries if timer.get("exhausted")),
        "denied_actions": dict(timer_denied_actions.most_common()),
    }
    if index >= len(logs):
        return {
            "actions": {},
            "by_turn": {},
            "upgrade_turns": {},
            "gold_spent": 0,
            "gold_gained": 0,
            "total_actions": 0,
            "turn_timer": timer_summary,
        }

    log = logs[index]
    actions = Counter(log.get("actions", {}))
    return {
        "actions": dict(actions.most_common()),
        "by_turn": {
            str(turn): dict(Counter(actions_for_turn).most_common())
            for turn, actions_for_turn in sorted(
                log.get("by_turn", {}).items(),
                key=lambda item: int(item[0]),
            )
        },
        "upgrade_turns": {
            str(tier): dict(Counter(turns).most_common())
            for tier, turns in sorted(
                log.get("upgrade_turns", {}).items(),
                key=lambda item: int(item[0]),
            )
        },
        "gold_spent": int(log.get("gold_spent", 0)),
        "gold_gained": int(log.get("gold_gained", 0)),
        "total_actions": sum(actions.values()),
        "turn_timer": timer_summary,
    }


def _composition_card_row(minion: Any, position: int) -> dict[str, Any]:
    from hsrl.core.enums import GameTag

    atk = int(getattr(minion, "atk", minion.get_tag(GameTag.ATK, 0)) or 0)
    health = int(getattr(minion, "health", minion.get_tag(GameTag.HEALTH, 0)) or 0)
    return {
        "position": position,
        "card_id": minion.get_tag(GameTag.CARD_ID),
        "name": minion.get_tag(GameTag.NAME, minion.get_tag(GameTag.CARD_ID)),
        "atk": atk,
        "health": health,
        "stats": atk + health,
        "tier": minion.tech_level,
        "race": getattr(getattr(minion, "race", None), "name", "none").lower(),
        "golden": bool(minion.get_tag(GameTag.GOLDEN, False)),
    }


def _largest_composition_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not cards:
        return []
    picked: dict[int, dict[str, Any]] = {}
    for key in ("stats", "atk", "health"):
        row = max(
            cards,
            key=lambda item: (
                int(item.get(key, 0) or 0),
                int(item.get("stats", 0) or 0),
                -int(item.get("position", 0) or 0),
            ),
        )
        picked[int(row.get("position", 0) or 0)] = row
    return sorted(
        picked.values(),
        key=lambda item: (
            -int(item.get("stats", 0) or 0),
            -int(item.get("health", 0) or 0),
            -int(item.get("atk", 0) or 0),
            int(item.get("position", 0) or 0),
        ),
    )


def _composition_label_from_tribes(tribe_counts: Counter) -> tuple[str, str]:
    ranked = sorted(tribe_counts.items(), key=lambda item: (-item[1], item[0]))
    specific_ranked = [(tribe, count) for tribe, count in ranked if tribe != "all"]
    if not specific_ranked:
        primary = ranked[0][0]
        return primary, primary.title()

    primary = specific_ranked[0][0]
    off_types = [
        (tribe, count)
        for tribe, count in ranked
        if tribe != primary
    ]
    off_type_total = sum(count for _, count in off_types)
    if off_type_total < 2:
        return primary, primary.title()

    if len(off_types) == 1:
        secondary = off_types[0][0]
    else:
        top_count = off_types[0][1]
        top_tied = sum(1 for _, count in off_types if count == top_count)
        secondary = off_types[0][0] if top_count >= 2 and top_tied == 1 else "mixed"
    return f"{primary}+{secondary}", f"{primary.title()} / {secondary.title()}"


def summarize_composition(player: Any, include_board_cards: bool) -> dict[str, Any]:
    from hsrl.agents.combo_packages import detect_combo_packages
    from hsrl.core.enums import Race

    board = player.get_board_minions()
    card_rows = [
        _composition_card_row(minion, position)
        for position, minion in enumerate(board)
    ]
    tribe_counts: Counter = Counter()
    for minion in board:
        race = getattr(minion, "race", None)
        if race is None or race in (Race.INVALID, Race.NONE):
            continue
        tribe_counts[race.name.lower()] += 1

    if not board:
        key = "empty"
        label = "Empty board"
    elif not tribe_counts:
        key = "neutral"
        label = "Neutral"
    else:
        key, label = _composition_label_from_tribes(tribe_counts)

    composition = {
        "key": key,
        "label": label,
        "board_size": len(board),
        "tribes": dict(sorted(tribe_counts.items())),
        "largest_cards": _largest_composition_cards(card_rows),
        "combo_packages": detect_combo_packages(board),
    }
    if include_board_cards:
        composition["cards"] = card_rows
    return composition


def _is_not_eliminated(player: Any) -> bool:
    return player.health > 0 and not hasattr(player, "_death_order")


def rank_players(game: Any) -> list[tuple[int, Any]]:
    live_players = [
        (index, player)
        for index, player in enumerate(game.players)
        if _is_not_eliminated(player)
    ]
    dead_players = [
        (index, player)
        for index, player in enumerate(game.players)
        if not _is_not_eliminated(player)
    ]

    live_players.sort(
        key=lambda item: (
            -item[1].health,
            -item[1].tavern_tier,
            -_board_size(item[1]),
            item[0],
        )
    )
    dead_players.sort(
        key=lambda item: (
            -getattr(item[1], "_death_order", 0),
            -getattr(item[1], "_death_turn", 0),
            -item[1].health,
            -item[1].tavern_tier,
            -_board_size(item[1]),
            item[0],
        )
    )
    return live_players + dead_players


def summarize_game(
    game: Any,
    seed: int,
    seconds: float,
    hero_ids: list[str],
    include_board_cards: bool,
    record_decisions: bool,
) -> dict[str, Any]:
    ranked = rank_players(game)
    placements = {index: place for place, (index, _player) in enumerate(ranked, start=1)}

    players = []
    for index, player in enumerate(game.players):
        composition = summarize_composition(player, include_board_cards)
        players.append(
            {
                "seat": index + 1,
                "hero_id": hero_ids[index] if index < len(hero_ids) else f"seat_{index + 1}",
                "name": _player_name(player, f"Player {index + 1}"),
                "placement": placements[index],
                "health": player.health,
                "tier": player.tavern_tier,
                "board_size": composition["board_size"],
                "composition": composition,
                "decisions": summarize_decisions(player) if record_decisions else None,
                "alive": _is_not_eliminated(player),
                "death_turn": getattr(player, "_death_turn", None),
                "death_order": getattr(player, "_death_order", None),
            }
        )

    return {
        "seed": seed,
        "hero_ids": hero_ids,
        "seconds": seconds,
        "turn": getattr(game, "turn", None),
        "state": str(getattr(game, "state", None)),
        "survivors": sum(1 for player in game.players if _is_not_eliminated(player)),
        "queue_truncations": int(getattr(game, "_queue_truncations", 0)),
        "last_queue_truncation": getattr(game, "_last_queue_truncation", None),
        "players": players,
    }


def run_one_game(
    seed: int,
    selection: str,
    fixed_hero_ids: list[str],
    hero_pool: list[str],
    max_turns: int,
    apply_anomaly: bool,
    include_board_cards: bool,
    record_decisions: bool,
    policy: str,
    policy_weights: dict[str, float] | None,
    validation_mode: str,
    validation_failures_dir: Path | None,
    validation_max_failures: int,
) -> dict[str, Any]:
    from hsrl.core.game import Game

    hero_ids = select_hero_ids(seed, selection, fixed_hero_ids, hero_pool)
    started = time.perf_counter()
    game = Game.create_game(
        hero_ids=hero_ids,
        seed=seed,
        apply_anomaly=apply_anomaly,
    )
    game.recruit_policy_name = policy
    if policy == "strategic" and policy_weights:
        from hsrl.agents.strategic_policy import StrategicRecruitPolicy

        game._strategic_recruit_policy = StrategicRecruitPolicy(policy_weights)
    elif policy == "smart":
        from hsrl.agents.smart_strategic_policy import SmartStrategicPolicy

        game._strategic_recruit_policy = SmartStrategicPolicy(policy_weights or {})
    elif policy == "undead-focus":
        from hsrl.agents.undead_focus_policy import UndeadFocusPolicy

        game._strategic_recruit_policy = UndeadFocusPolicy(policy_weights or {})
    if record_decisions:
        attach_decision_recorder(game)
    _install_benchmark_validation(
        game,
        seed=seed,
        hero_ids=hero_ids,
        mode=validation_mode,
        failures_dir=validation_failures_dir,
        max_failure_files=validation_max_failures,
    )
    game.run_full_game(max_turns)
    _validate_benchmark_game(
        game,
        seed=seed,
        hero_ids=hero_ids,
        mode=validation_mode,
        phase="end",
        failures_dir=validation_failures_dir,
        max_failure_files=validation_max_failures,
    )
    return summarize_game(
        game,
        seed,
        time.perf_counter() - started,
        hero_ids,
        include_board_cards,
        record_decisions,
    )


def worker_main(
    worker_id: int,
    counter: Any,
    lock: Any,
    end_seed: int,
    result_queue: Any,
    selection: str,
    fixed_hero_ids: list[str],
    hero_pool: list[str],
    completed_seeds: set[int],
    max_turns: int,
    apply_anomaly: bool,
    include_board_cards: bool,
    record_decisions: bool,
    policy: str,
    policy_weights: dict[str, float] | None,
    validation_mode: str,
    validation_failures_dir: Path | None,
    validation_max_failures: int,
) -> None:
    try:
        import_card_registries()
        result_queue.put({"type": "ready", "worker_id": worker_id, "pid": os.getpid()})
        while True:
            seed = _claim_seed(counter, lock, end_seed)
            if seed is None:
                result_queue.put({"type": "done", "worker_id": worker_id})
                return
            if seed in completed_seeds:
                continue

            result_queue.put({"type": "start", "worker_id": worker_id, "seed": seed})
            try:
                result = run_one_game(
                    seed,
                    selection,
                    fixed_hero_ids,
                    hero_pool,
                    max_turns,
                    apply_anomaly,
                    include_board_cards,
                    record_decisions,
                    policy,
                    policy_weights,
                    validation_mode,
                    validation_failures_dir,
                    validation_max_failures,
                )
            except BaseException as exc:  # noqa: BLE001
                event = {
                    "type": "error",
                    "worker_id": worker_id,
                    "seed": seed,
                    "error_type": type(exc).__name__,
                    "message": str(exc),
                    "traceback": traceback.format_exc(),
                }
                event.update(_validation_exception_fields(exc))
                result_queue.put(event)
            else:
                result_queue.put({"type": "result", "worker_id": worker_id, "result": result})
    except BaseException as exc:  # noqa: BLE001
        event = {
            "type": "fatal",
            "worker_id": worker_id,
            "error_type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
        event.update(_validation_exception_fields(exc))
        result_queue.put(event)


def single_seed_worker(
    result_queue: Any,
    seed: int,
    selection: str,
    fixed_hero_ids: list[str],
    hero_pool: list[str],
    max_turns: int,
    apply_anomaly: bool,
    include_board_cards: bool,
    record_decisions: bool,
    policy: str,
    policy_weights: dict[str, float] | None,
    validation_mode: str,
    validation_failures_dir: Path | None,
    validation_max_failures: int,
) -> None:
    try:
        import_card_registries()
        result = run_one_game(
            seed,
            selection,
            fixed_hero_ids,
            hero_pool,
            max_turns,
            apply_anomaly,
            include_board_cards,
            record_decisions,
            policy,
            policy_weights,
            validation_mode,
            validation_failures_dir,
            validation_max_failures,
        )
    except BaseException as exc:  # noqa: BLE001
        event = {
            "type": "error",
            "seed": seed,
            "error_type": type(exc).__name__,
            "message": str(exc),
            "traceback": traceback.format_exc(),
        }
        event.update(_validation_exception_fields(exc))
        result_queue.put(event)
    else:
        result_queue.put({"type": "result", "result": result})


def retry_timed_out_seed(
    ctx: Any,
    seed: int,
    args: argparse.Namespace,
) -> dict[str, Any]:
    """Run one timed-out seed in a fresh process and return a result/error event."""
    result_queue = ctx.Queue()
    process = ctx.Process(
        target=single_seed_worker,
        args=(
            result_queue,
            seed,
            args.hero_selection,
            args.hero_ids,
            args.hero_pool,
            args.max_turns,
            not args.no_anomaly,
            args.include_board_cards,
            not args.no_decisions,
            args.policy,
            args.policy_weights_data,
            args.validate_mode,
            args.validation_failures_dir,
            args.validation_max_failures,
        ),
    )
    process.start()
    started_at = time.perf_counter()
    while True:
        try:
            event = result_queue.get(timeout=0.25)
        except queue.Empty:
            event = None
        if event is not None:
            terminate_process(process)
            return event
        if args.game_timeout_seconds > 0 and time.perf_counter() - started_at > args.game_timeout_seconds:
            terminate_process(process)
            return {
                "type": "timeout",
                "seed": seed,
                "error_type": "Timeout",
                "message": f"retry exceeded {args.game_timeout_seconds:.3f}s",
                "traceback": "",
            }
        if not process.is_alive():
            process.join(timeout=0.2)
            return {
                "type": "worker_crash",
                "seed": seed,
                "error_type": f"ExitCode{process.exitcode}",
                "message": "timeout retry worker exited without a result",
                "traceback": "",
            }


@dataclass
class HeroStats:
    hero_id: str
    name: str = ""
    games: int = 0
    wins: int = 0
    top4: int = 0
    total_placement: int = 0
    total_health: int = 0
    total_tier: int = 0
    placement_counts: Counter = field(default_factory=Counter)

    def add(self, row: dict[str, Any]) -> None:
        self.name = row["name"]
        self.games += 1
        placement = int(row["placement"])
        self.total_placement += placement
        self.total_health += int(row["health"])
        self.total_tier += int(row["tier"])
        self.placement_counts[placement] += 1
        if placement == 1:
            self.wins += 1
        if placement <= 4:
            self.top4 += 1

    def to_dict(self) -> dict[str, Any]:
        avg_place = self.total_placement / self.games if self.games else 0.0
        win_low, win_high = wilson_interval(self.wins, self.games)
        top4_low, top4_high = wilson_interval(self.top4, self.games)
        return {
            "hero_id": self.hero_id,
            "name": self.name,
            "games": self.games,
            "wins": self.wins,
            "win_rate": self.wins / self.games if self.games else 0.0,
            "win_ci95": [win_low, win_high],
            "top4": self.top4,
            "top4_rate": self.top4 / self.games if self.games else 0.0,
            "top4_ci95": [top4_low, top4_high],
            "avg_placement": avg_place,
            "avg_health": self.total_health / self.games if self.games else 0.0,
            "avg_tier": self.total_tier / self.games if self.games else 0.0,
            "total_placement": self.total_placement,
            "total_health": self.total_health,
            "total_tier": self.total_tier,
            "placements": {str(place): self.placement_counts.get(place, 0) for place in range(1, 9)},
        }


@dataclass
class CompositionStats:
    key: str
    label: str = ""
    games: int = 0
    wins: int = 0
    top4: int = 0
    total_placement: int = 0
    total_board_size: int = 0
    placement_counts: Counter = field(default_factory=Counter)
    hero_counts: Counter = field(default_factory=Counter)
    tribe_counts: Counter = field(default_factory=Counter)

    def add(self, row: dict[str, Any]) -> None:
        composition = row.get("composition", {})
        self.label = composition.get("label") or self.label or self.key
        self.games += 1
        placement = int(row["placement"])
        self.total_placement += placement
        self.total_board_size += int(composition.get("board_size", row.get("board_size", 0)))
        self.placement_counts[placement] += 1
        self.hero_counts[row["hero_id"]] += 1
        self.tribe_counts.update(
            {str(tribe): int(count) for tribe, count in composition.get("tribes", {}).items()}
        )
        if placement == 1:
            self.wins += 1
        if placement <= 4:
            self.top4 += 1

    def to_dict(self) -> dict[str, Any]:
        avg_place = self.total_placement / self.games if self.games else 0.0
        win_low, win_high = wilson_interval(self.wins, self.games)
        top4_low, top4_high = wilson_interval(self.top4, self.games)
        return {
            "key": self.key,
            "label": self.label or self.key,
            "games": self.games,
            "wins": self.wins,
            "win_rate": self.wins / self.games if self.games else 0.0,
            "win_ci95": [win_low, win_high],
            "top4": self.top4,
            "top4_rate": self.top4 / self.games if self.games else 0.0,
            "top4_ci95": [top4_low, top4_high],
            "avg_placement": avg_place,
            "avg_board_size": self.total_board_size / self.games if self.games else 0.0,
            "total_placement": self.total_placement,
            "total_board_size": self.total_board_size,
            "placements": {str(place): self.placement_counts.get(place, 0) for place in range(1, 9)},
            "hero_counts": dict(self.hero_counts.most_common(12)),
            "tribe_counts": dict(self.tribe_counts.most_common()),
        }


@dataclass
class ComboStats:
    key: str
    label: str = ""
    games: int = 0
    wins: int = 0
    top4: int = 0
    total_placement: int = 0
    total_package_score: float = 0.0
    placement_counts: Counter = field(default_factory=Counter)
    hero_counts: Counter = field(default_factory=Counter)
    composition_counts: Counter = field(default_factory=Counter)
    role_counts: Counter = field(default_factory=Counter)
    card_counts: Counter = field(default_factory=Counter)

    def add(self, row: dict[str, Any], package: dict[str, Any]) -> None:
        composition = row.get("composition", {})
        if not isinstance(composition, dict):
            composition = {}
        self.label = str(package.get("label") or self.label or self.key)
        self.games += 1
        placement = int(row["placement"])
        self.total_placement += placement
        self.total_package_score += float(package.get("score", 0.0) or 0.0)
        self.placement_counts[placement] += 1
        self.hero_counts[row["hero_id"]] += 1
        self.composition_counts[str(composition.get("key", "unknown"))] += 1
        self.role_counts.update(
            {str(role): int(count) for role, count in (package.get("roles", {}) or {}).items()}
        )
        self.card_counts.update(
            {str(card_id): int(count) for card_id, count in (package.get("cards", {}) or {}).items()}
        )
        if placement == 1:
            self.wins += 1
        if placement <= 4:
            self.top4 += 1

    def to_dict(self) -> dict[str, Any]:
        avg_place = self.total_placement / self.games if self.games else 0.0
        win_low, win_high = wilson_interval(self.wins, self.games)
        top4_low, top4_high = wilson_interval(self.top4, self.games)
        return {
            "key": self.key,
            "label": self.label or self.key,
            "games": self.games,
            "wins": self.wins,
            "win_rate": self.wins / self.games if self.games else 0.0,
            "win_ci95": [win_low, win_high],
            "top4": self.top4,
            "top4_rate": self.top4 / self.games if self.games else 0.0,
            "top4_ci95": [top4_low, top4_high],
            "avg_placement": avg_place,
            "avg_package_score": self.total_package_score / self.games if self.games else 0.0,
            "total_placement": self.total_placement,
            "total_package_score": self.total_package_score,
            "placements": {str(place): self.placement_counts.get(place, 0) for place in range(1, 9)},
            "hero_counts": dict(self.hero_counts.most_common(12)),
            "composition_counts": dict(self.composition_counts.most_common(8)),
            "role_counts": dict(self.role_counts.most_common()),
            "card_counts": dict(self.card_counts.most_common(16)),
        }


@dataclass
class DecisionStats:
    players: int = 0
    total_gold_spent: int = 0
    total_gold_gained: int = 0
    action_counts: Counter = field(default_factory=Counter)
    turn_action_counts: dict[str, Counter] = field(default_factory=dict)
    turn_player_counts: Counter = field(default_factory=Counter)
    upgrade_turn_counts: dict[str, Counter] = field(default_factory=dict)
    placement_action_counts: dict[int, Counter] = field(default_factory=dict)
    placement_player_counts: Counter = field(default_factory=Counter)
    placement_gold_spent: Counter = field(default_factory=Counter)

    def add(self, row: dict[str, Any]) -> None:
        decisions = row.get("decisions", {})
        actions = Counter({str(name): int(count) for name, count in decisions.get("actions", {}).items()})
        placement = int(row["placement"])

        self.players += 1
        self.action_counts.update(actions)
        self.total_gold_spent += int(decisions.get("gold_spent", 0))
        self.total_gold_gained += int(decisions.get("gold_gained", 0))
        self.placement_player_counts[placement] += 1
        self.placement_gold_spent[placement] += int(decisions.get("gold_spent", 0))
        self.placement_action_counts.setdefault(placement, Counter()).update(actions)

        for turn, turn_actions in decisions.get("by_turn", {}).items():
            turn_key = str(turn)
            parsed_actions = Counter({str(name): int(count) for name, count in turn_actions.items()})
            if parsed_actions:
                self.turn_action_counts.setdefault(turn_key, Counter()).update(parsed_actions)
                self.turn_player_counts[turn_key] += 1

        for tier, turns in decisions.get("upgrade_turns", {}).items():
            tier_key = str(tier)
            parsed_turns = Counter({str(turn): int(count) for turn, count in turns.items()})
            self.upgrade_turn_counts.setdefault(tier_key, Counter()).update(parsed_turns)

    def to_dict(self) -> dict[str, Any]:
        total_actions = sum(self.action_counts.values())
        turn_rows = []
        for turn, actions in sorted(self.turn_action_counts.items(), key=lambda item: int(item[0])):
            turn_total = sum(actions.values())
            players_with_actions = self.turn_player_counts.get(turn, 0)
            turn_rows.append(
                {
                    "turn": int(turn),
                    "players_with_actions": players_with_actions,
                    "total_actions": turn_total,
                    "avg_actions_per_active_player": (
                        turn_total / players_with_actions if players_with_actions else 0.0
                    ),
                    "actions": dict(actions.most_common()),
                }
            )

        upgrade_curve = []
        for tier, turn_counts in sorted(self.upgrade_turn_counts.items(), key=lambda item: int(item[0])):
            total = sum(turn_counts.values())
            most_common_turn = turn_counts.most_common(1)[0][0] if turn_counts else None
            upgrade_curve.append(
                {
                    "tier": int(tier),
                    "upgrades": total,
                    "most_common_turn": int(most_common_turn) if most_common_turn is not None else None,
                    "turn_counts": {
                        str(turn): turn_counts[str(turn)]
                        for turn in sorted((int(turn) for turn in turn_counts), key=int)
                    },
                }
            )

        by_placement = []
        for place in range(1, 9):
            players = self.placement_player_counts.get(place, 0)
            actions = self.placement_action_counts.get(place, Counter())
            place_total_actions = sum(actions.values())
            by_placement.append(
                {
                    "placement": place,
                    "players": players,
                    "total_actions": place_total_actions,
                    "avg_actions_per_player": place_total_actions / players if players else 0.0,
                    "avg_gold_spent": self.placement_gold_spent.get(place, 0) / players if players else 0.0,
                    "actions": dict(actions.most_common()),
                }
            )

        return {
            "players": self.players,
            "total_actions": total_actions,
            "avg_actions_per_player": total_actions / self.players if self.players else 0.0,
            "total_gold_spent": self.total_gold_spent,
            "avg_gold_spent": self.total_gold_spent / self.players if self.players else 0.0,
            "total_gold_gained": self.total_gold_gained,
            "avg_gold_gained": self.total_gold_gained / self.players if self.players else 0.0,
            "actions": dict(self.action_counts.most_common()),
            "turns": turn_rows,
            "upgrade_curve": upgrade_curve,
            "by_placement": by_placement,
        }


def strategy_pct(value: Any) -> str:
    return f"{float(value or 0) * 100:.1f}%"


def strategy_score(row: dict[str, Any]) -> float:
    avg_placement = float(row.get("avg_placement", 8.0) or 8.0)
    placement_score = max(0.0, min(1.0, (8.5 - avg_placement) / 7.5))
    return (
        45.0 * float(row.get("top4_rate", 0.0) or 0.0)
        + 35.0 * float(row.get("win_rate", 0.0) or 0.0)
        + 20.0 * placement_score
    )


def ranked_tier(rank: int, total: int) -> str:
    if total <= 0:
        return "Unranked"
    share = rank / total
    if rank == 1 or share <= 0.10:
        return "S"
    if share <= 0.25:
        return "A"
    if share <= 0.55:
        return "B"
    if share <= 0.80:
        return "C"
    return "D"


def strategy_confidence(row: dict[str, Any], sample_floor: int) -> str:
    games = int(row.get("games", 0) or 0)
    top4_ci = row.get("top4_ci95", [])
    width = 1.0
    if isinstance(top4_ci, list) and len(top4_ci) == 2:
        width = max(0.0, float(top4_ci[1]) - float(top4_ci[0]))
    if games >= max(sample_floor * 5, 5_000) and width <= 0.035:
        return "high"
    if games >= sample_floor and width <= 0.08:
        return "medium"
    return "low"


def strategy_recommendation(tier: str, entity: str) -> str:
    if tier == "S":
        return f"Priority {entity}; treat as a top simulated option."
    if tier == "A":
        return f"Strong {entity}; take when it matches comfort or lobby context."
    if tier == "B":
        return f"Playable {entity}; use as a baseline, not a force."
    if tier == "C":
        return f"Selective {entity}; needs supporting context."
    if tier == "D":
        return f"Avoid forcing this {entity} from current simulation evidence."
    return "Not enough evidence for a recommendation."


def top_counter_rows(counter: dict[str, Any], limit: int = 4) -> dict[str, int]:
    return {
        str(key): int(value)
        for key, value in sorted(
            counter.items(),
            key=lambda item: (-int(item[1] or 0), str(item[0])),
        )[:limit]
    }


def build_strategy(summary: dict[str, Any]) -> dict[str, Any]:
    totals = summary.get("totals", {})
    config = summary.get("config", {})
    heroes = list(summary.get("heroes", []))
    compositions = list(summary.get("compositions", []))
    combos = list(summary.get("combo_packages", []))
    decisions = summary.get("decisions", {})
    succeeded = int(totals.get("succeeded", 0) or 0)
    expected = int(totals.get("expected_games", config.get("games", 0)) or 0)
    issue_count = (
        int(totals.get("failed", 0) or 0)
        + int(totals.get("timed_out", 0) or 0)
        + int(totals.get("worker_crashes", 0) or 0)
    )
    truncation_games = int(totals.get("games_with_queue_truncation", 0) or 0)
    truncation_rate = truncation_games / succeeded if succeeded else 0.0
    player_samples = sum(int(row.get("games", 0) or 0) for row in compositions) or succeeded * 8
    hero_sample_floor = max(100, min(5_000, succeeded // 20 if succeeded else 100))
    comp_sample_floor = max(50, min(2_000, player_samples // 1_000 if player_samples else 50))
    combo_sample_floor = max(25, min(1_000, player_samples // 2_000 if player_samples else 25))

    caveats: list[dict[str, Any]] = []
    if issue_count:
        caveats.append(
            {
                "level": "review",
                "message": f"{issue_count} failed, timed out, or crashed game(s) are excluded from strategy rankings.",
            }
        )
    if expected and succeeded < expected:
        caveats.append(
            {
                "level": "review",
                "message": f"{succeeded} of {expected} requested games succeeded.",
            }
        )
    if truncation_games:
        caveats.append(
            {
                "level": "caution",
                "message": (
                    f"Queue truncation affected {strategy_pct(truncation_rate)} of successful games; "
                    "treat action-loop-heavy conclusions as provisional."
                ),
            }
        )
    if config.get("record_decisions") is False:
        caveats.append(
            {
                "level": "info",
                "message": "Decision recording was disabled; hero and comp rankings remain available but curve guidance is omitted.",
            }
        )

    sorted_heroes = sorted(
        heroes,
        key=lambda row: (
            -strategy_score(row),
            float(row.get("avg_placement", 8.0) or 8.0),
            str(row.get("name", "")),
        ),
    )
    hero_tiers = []
    for rank, row in enumerate(sorted_heroes, start=1):
        tier = ranked_tier(rank, len(sorted_heroes))
        confidence = strategy_confidence(row, hero_sample_floor)
        row_caveats = []
        if confidence != "high":
            row_caveats.append(f"{confidence} confidence at {int(row.get('games', 0) or 0)} samples")
        hero_tiers.append(
            {
                "rank": rank,
                "tier": tier,
                "hero_id": row.get("hero_id", ""),
                "name": row.get("name", row.get("hero_id", "")),
                "games": int(row.get("games", 0) or 0),
                "score": round(strategy_score(row), 4),
                "avg_placement": row.get("avg_placement", 0.0),
                "top4_rate": row.get("top4_rate", 0.0),
                "win_rate": row.get("win_rate", 0.0),
                "confidence": confidence,
                "recommendation": strategy_recommendation(tier, "hero"),
                "evidence": (
                    f"{float(row.get('avg_placement', 0.0) or 0.0):.2f} avg place, "
                    f"{strategy_pct(row.get('top4_rate', 0.0))} top-four, "
                    f"{strategy_pct(row.get('win_rate', 0.0))} win over {int(row.get('games', 0) or 0)} games."
                ),
                "caveats": row_caveats,
            }
        )

    sorted_compositions = sorted(
        compositions,
        key=lambda row: (
            -strategy_score(row),
            float(row.get("avg_placement", 8.0) or 8.0),
            -int(row.get("games", 0) or 0),
            str(row.get("label", "")),
        ),
    )
    composition_lines = []
    for rank, row in enumerate(sorted_compositions[:30], start=1):
        tier = ranked_tier(rank, min(len(sorted_compositions), 30))
        confidence = strategy_confidence(row, comp_sample_floor)
        games = int(row.get("games", 0) or 0)
        row_caveats = []
        if games < comp_sample_floor:
            row_caveats.append(f"below comp sample floor of {comp_sample_floor}")
        if confidence == "low" and games >= comp_sample_floor:
            row_caveats.append("wide top-four confidence interval")
        composition_lines.append(
            {
                "rank": rank,
                "tier": tier,
                "key": row.get("key", ""),
                "label": row.get("label", row.get("key", "")),
                "games": games,
                "score": round(strategy_score(row), 4),
                "avg_placement": row.get("avg_placement", 0.0),
                "top4_rate": row.get("top4_rate", 0.0),
                "win_rate": row.get("win_rate", 0.0),
                "confidence": confidence,
                "recommendation": strategy_recommendation(tier, "comp line"),
                "top_heroes": top_counter_rows(row.get("hero_counts", {}), 3),
                "tribes": top_counter_rows(row.get("tribe_counts", {}), 5),
                "evidence": (
                    f"{float(row.get('avg_placement', 0.0) or 0.0):.2f} avg place, "
                    f"{strategy_pct(row.get('top4_rate', 0.0))} top-four, "
                    f"{strategy_pct(row.get('win_rate', 0.0))} win over {games} finals."
                ),
                "caveats": row_caveats,
            }
        )

    sorted_combos = sorted(
        combos,
        key=lambda row: (
            -strategy_score(row),
            float(row.get("avg_placement", 8.0) or 8.0),
            -int(row.get("games", 0) or 0),
            str(row.get("label", "")),
        ),
    )
    combo_lines = []
    for rank, row in enumerate(sorted_combos[:30], start=1):
        tier = ranked_tier(rank, min(len(sorted_combos), 30))
        confidence = strategy_confidence(row, combo_sample_floor)
        games = int(row.get("games", 0) or 0)
        row_caveats = []
        if games < combo_sample_floor:
            row_caveats.append(f"below combo sample floor of {combo_sample_floor}")
        if confidence == "low" and games >= combo_sample_floor:
            row_caveats.append("wide top-four confidence interval")
        combo_lines.append(
            {
                "rank": rank,
                "tier": tier,
                "key": row.get("key", ""),
                "label": row.get("label", row.get("key", "")),
                "games": games,
                "score": round(strategy_score(row), 4),
                "avg_placement": row.get("avg_placement", 0.0),
                "top4_rate": row.get("top4_rate", 0.0),
                "win_rate": row.get("win_rate", 0.0),
                "avg_package_score": row.get("avg_package_score", 0.0),
                "confidence": confidence,
                "recommendation": strategy_recommendation(tier, "combo package"),
                "top_heroes": top_counter_rows(row.get("hero_counts", {}), 3),
                "top_compositions": top_counter_rows(row.get("composition_counts", {}), 4),
                "roles": top_counter_rows(row.get("role_counts", {}), 6),
                "top_cards": top_counter_rows(row.get("card_counts", {}), 6),
                "evidence": (
                    f"{float(row.get('avg_placement', 0.0) or 0.0):.2f} avg place, "
                    f"{strategy_pct(row.get('top4_rate', 0.0))} top-four, "
                    f"{strategy_pct(row.get('win_rate', 0.0))} win over {games} finals."
                ),
                "caveats": row_caveats,
            }
        )

    turn_plan = []
    for row in decisions.get("upgrade_curve", []) if isinstance(decisions, dict) else []:
        tier = row.get("tier")
        turn = row.get("most_common_turn")
        if tier is None or turn is None:
            continue
        turn_plan.append(
            {
                "kind": "upgrade",
                "label": f"Tavern {tier}",
                "turn": int(turn),
                "samples": int(row.get("upgrades", 0) or 0),
                "recommendation": f"Most common simulated timing upgrades to Tavern {tier} on turn {turn}.",
                "evidence": ", ".join(
                    f"T{turn_key}: {count}"
                    for turn_key, count in list(row.get("turn_counts", {}).items())[:6]
                ),
            }
        )

    turn_pressure = []
    if isinstance(decisions, dict):
        pressure_rows = sorted(
            decisions.get("turns", []),
            key=lambda row: -int(row.get("total_actions", 0) or 0),
        )
        for row in pressure_rows[:8]:
            turn_pressure.append(
                {
                    "turn": int(row.get("turn", 0) or 0),
                    "players": int(row.get("players_with_actions", 0) or 0),
                    "total_actions": int(row.get("total_actions", 0) or 0),
                    "avg_actions_per_active_player": row.get("avg_actions_per_active_player", 0.0),
                    "top_actions": top_counter_rows(row.get("actions", {}), 5),
                    "signal": f"Turn {row.get('turn', 'n/a')} is one of the highest-pressure simulated economy turns.",
                }
            )

    return {
        "schema_version": 1,
        "sample_floors": {
            "hero_games": hero_sample_floor,
            "composition_finals": comp_sample_floor,
            "combo_finals": combo_sample_floor,
        },
        "notes": [
            "Strategy tiers are derived from this simulator output only; they are not live ladder data.",
            "Rankings combine average placement, top-four rate, and win rate, then annotate sample confidence separately.",
            "Combo lines rank detected final-board engines such as deathrattle chains, spell engines, and blood-gem engines.",
        ],
        "hero_tiers": hero_tiers,
        "composition_lines": composition_lines,
        "combo_lines": combo_lines,
        "turn_plan": turn_plan,
        "turn_pressure": turn_pressure,
        "caveats": caveats,
    }


@dataclass
class BenchmarkStats:
    expected_games: int
    slow_limit: int
    started_at: float = field(default_factory=time.perf_counter)
    succeeded: int = 0
    failed: int = 0
    timed_out: int = 0
    worker_crashes: int = 0
    validation_failures: int = 0
    total_game_seconds: float = 0.0
    queue_truncations: int = 0
    games_with_queue_truncation: int = 0
    turn_counts: Counter = field(default_factory=Counter)
    survivor_counts: Counter = field(default_factory=Counter)
    hero_stats: dict[str, HeroStats] = field(default_factory=dict)
    composition_stats: dict[str, CompositionStats] = field(default_factory=dict)
    combo_stats: dict[str, ComboStats] = field(default_factory=dict)
    decision_stats: DecisionStats = field(default_factory=DecisionStats)
    error_signatures: Counter = field(default_factory=Counter)
    error_examples: list[dict[str, Any]] = field(default_factory=list)
    slow_games: list[tuple[float, dict[str, Any]]] = field(default_factory=list)
    top_attack_minions: list[dict[str, Any]] = field(default_factory=list)
    top_health_minions: list[dict[str, Any]] = field(default_factory=list)
    top_stat_minions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def finished(self) -> int:
        return self.succeeded + self.failed + self.timed_out + self.worker_crashes

    def add_result(self, result: dict[str, Any]) -> None:
        self.succeeded += 1
        seconds = float(result["seconds"])
        self.total_game_seconds += seconds
        self.turn_counts[result["turn"]] += 1
        self.survivor_counts[result["survivors"]] += 1
        truncations = int(result.get("queue_truncations", 0))
        self.queue_truncations += truncations
        if truncations:
            self.games_with_queue_truncation += 1

        slow_item = {
            "seed": result["seed"],
            "seconds": seconds,
            "turn": result["turn"],
            "survivors": result["survivors"],
            "queue_truncations": truncations,
        }
        if len(self.slow_games) < self.slow_limit:
            heapq.heappush(self.slow_games, (seconds, slow_item))
        elif self.slow_games and seconds > self.slow_games[0][0]:
            heapq.heapreplace(self.slow_games, (seconds, slow_item))

        for row in result["players"]:
            hero_id = row["hero_id"]
            if hero_id not in self.hero_stats:
                self.hero_stats[hero_id] = HeroStats(hero_id=hero_id)
            self.hero_stats[hero_id].add(row)

            composition = row.get("composition", {})
            composition_key = composition.get("key", "unknown")
            if composition_key not in self.composition_stats:
                self.composition_stats[composition_key] = CompositionStats(key=composition_key)
            self.composition_stats[composition_key].add(row)
            for package in composition.get("combo_packages", []) or []:
                combo_key = str(package.get("key") or "")
                if not combo_key:
                    continue
                if combo_key not in self.combo_stats:
                    self.combo_stats[combo_key] = ComboStats(key=combo_key)
                self.combo_stats[combo_key].add(row, package)
            if row.get("decisions") is not None:
                self.decision_stats.add(row)
            self.add_largest_minions(result, row)

    def add_largest_minions(self, result: dict[str, Any], row: dict[str, Any]) -> None:
        composition = row.get("composition", {}) if isinstance(row.get("composition"), dict) else {}
        cards = composition.get("cards") or composition.get("largest_cards") or []
        for minion in cards:
            enriched = {
                **minion,
                "seed": result["seed"],
                "turn": result.get("turn"),
                "survivors": result.get("survivors"),
                "seat": row.get("seat"),
                "hero_id": row.get("hero_id"),
                "hero_name": row.get("name"),
                "placement": row.get("placement"),
            }
            self._keep_top_minion(self.top_attack_minions, enriched, "atk")
            self._keep_top_minion(self.top_health_minions, enriched, "health")
            self._keep_top_minion(self.top_stat_minions, enriched, "stats")

    def _keep_top_minion(
        self,
        rows: list[dict[str, Any]],
        minion: dict[str, Any],
        key: str,
        limit: int = 50,
    ) -> None:
        rows.append(minion)
        rows.sort(
            key=lambda row: (
                int(row.get(key, 0) or 0),
                int(row.get("stats", 0) or 0),
                int(row.get("health", 0) or 0),
                int(row.get("atk", 0) or 0),
                -int(row.get("placement", 99) or 99),
                -int(row.get("seed", 0) or 0),
            ),
            reverse=True,
        )
        del rows[limit:]

    def add_error(
        self,
        seed: int | None,
        error_type: str,
        message: str,
        tb: str,
        kind: str = "error",
        details: dict[str, Any] | None = None,
    ) -> None:
        if kind == "timeout":
            self.timed_out += 1
        elif kind == "worker_crash":
            self.worker_crashes += 1
        else:
            self.failed += 1
        if details and details.get("validation_errors") is not None:
            self.validation_failures += 1

        signature = f"{kind}: {error_type}: {message[:160]}"
        self.error_signatures[signature] += 1
        if len(self.error_examples) < 50:
            example = {
                "kind": kind,
                "seed": seed,
                "error_type": error_type,
                "message": message,
                "traceback": tb,
            }
            if details:
                example.update(details)
            self.error_examples.append(example)

    def to_dict(self, args: argparse.Namespace, wall_seconds: float) -> dict[str, Any]:
        hero_rows = [stats.to_dict() for stats in self.hero_stats.values()]
        hero_rows.sort(key=lambda row: (row["avg_placement"], -row["win_rate"], row["name"]))
        composition_rows = [stats.to_dict() for stats in self.composition_stats.values()]
        composition_rows.sort(
            key=lambda row: (row["avg_placement"], -row["top4_rate"], -row["games"], row["label"])
        )
        combo_rows = [stats.to_dict() for stats in self.combo_stats.values()]
        combo_rows.sort(
            key=lambda row: (row["avg_placement"], -row["top4_rate"], -row["games"], row["label"])
        )
        slow_rows = [item for _seconds, item in sorted(self.slow_games, reverse=True)]

        summary = {
            "metadata": benchmark_metadata(args, wall_seconds, "benchmark"),
            "config": {
                "games": args.games,
                "seed_start": args.seed_start,
                "seed_end_exclusive": args.seed_start + args.games,
                "max_turns": args.max_turns,
                "workers": args.workers,
                "game_timeout_seconds": args.game_timeout_seconds,
                "timeout_retries": getattr(args, "timeout_retries", 0),
                "apply_anomaly": not args.no_anomaly,
                "hero_selection": args.hero_selection,
                "hero_ids": args.hero_ids if args.hero_selection == "fixed" else [],
                "hero_pool_size": len(args.hero_pool),
                "hero_pool_source_size": getattr(args, "hero_pool_source_size", len(args.hero_pool)),
                "real_only": bool(getattr(args, "real_only", False)),
                "excluded_hero_pool_size": len(getattr(args, "excluded_hero_pool_ids", [])),
                "excluded_hero_pool_ids": list(getattr(args, "excluded_hero_pool_ids", [])),
                "hero_pool_file": str(args.hero_pool_file) if args.hero_pool_file else None,
                "include_board_cards": args.include_board_cards,
                "record_decisions": not args.no_decisions,
                "policy": getattr(args, "policy", "strategic"),
                "policy_weights_file": str(args.policy_weights) if getattr(args, "policy_weights", None) else None,
                "policy_weights": getattr(args, "policy_weights_data", None),
                "validation_mode": getattr(args, "validate_mode", "off"),
                "validation_failures_dir": (
                    str(getattr(args, "validation_failures_dir", ""))
                    if getattr(args, "validation_failures_dir", None)
                    else None
                ),
                "validation_max_failures": int(getattr(args, "validation_max_failures", 0) or 0),
                "resumed": args.resume,
            },
            "totals": {
                "expected_games": self.expected_games,
                "finished": self.finished,
                "succeeded": self.succeeded,
                "failed": self.failed,
                "timed_out": self.timed_out,
                "worker_crashes": self.worker_crashes,
                "validation_failures": self.validation_failures,
                "queue_truncations": self.queue_truncations,
                "games_with_queue_truncation": self.games_with_queue_truncation,
                "wall_seconds": wall_seconds,
                "games_per_second": self.finished / wall_seconds if wall_seconds else 0.0,
                "successful_games_per_second": self.succeeded / wall_seconds if wall_seconds else 0.0,
                "avg_game_seconds": self.total_game_seconds / self.succeeded if self.succeeded else 0.0,
                "total_game_seconds": self.total_game_seconds,
            },
            "turn_counts": dict(sorted(self.turn_counts.items())),
            "survivor_counts": dict(sorted(self.survivor_counts.items())),
            "heroes": hero_rows,
            "compositions": composition_rows,
            "combo_packages": combo_rows,
            "decisions": self.decision_stats.to_dict(),
            "largest_minions": {
                "attack": self.top_attack_minions,
                "health": self.top_health_minions,
                "stats": self.top_stat_minions,
            },
            "slow_games": slow_rows,
            "error_signatures": dict(self.error_signatures.most_common()),
            "error_examples": self.error_examples,
            "placement_note": (
                "Placement uses engine-recorded elimination order for defeated players, "
                "with live players ranked by health, tier, board size, and seat index when max_turns ends."
            ),
            "composition_note": (
                "Compositions are derived from each player's final board at elimination or run end. "
                "One off-type minion is treated as a splash, while two or more off-type minions produce a mixed label. "
                "All-tribe minions contribute to tribe counts but are not a primary label when a specific tribe is present."
            ),
            "combo_note": (
                "Combo packages are detected from final boards using the same package definitions that inform policy scoring. "
                "A single final board can count toward multiple packages when it contains multiple active engines."
            ),
            "decision_note": (
                "Decision recording was disabled for this run."
                if args.no_decisions
                else (
                    "Decision aggregates are benchmark-observed economy/recruit events from the configured recruit policy: "
                    "buys, plays, sells, refreshes, upgrades, hero powers, trinket purchases, and discovers."
                )
            ),
        }
        summary["strategy"] = build_strategy(summary)
        return summary


def terminate_process(process: mp.Process) -> None:
    if not process.is_alive():
        process.join(timeout=0.2)
        return
    process.terminate()
    process.join(timeout=2.0)
    if process.is_alive() and hasattr(process, "kill"):
        process.kill()
        process.join(timeout=2.0)


def print_progress(stats: BenchmarkStats, started_at: float, every: int) -> None:
    if every <= 0 or stats.finished % every != 0:
        return
    elapsed = time.perf_counter() - started_at
    rate = stats.finished / elapsed if elapsed else 0.0
    print(
        f"progress finished={stats.finished}/{stats.expected_games} "
        f"ok={stats.succeeded} failed={stats.failed} timeout={stats.timed_out} "
        f"rate={rate:.2f}/s",
        flush=True,
    )


def load_existing_jsonl(
    jsonl_path: Path,
    stats: BenchmarkStats,
    seed_start: int,
    seed_end: int,
) -> set[int]:
    completed: set[int] = set()
    if not jsonl_path.exists():
        return completed

    with jsonl_path.open("r", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, start=1):
            line = line.strip()
            if not line:
                continue
            try:
                result = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Invalid JSONL at {jsonl_path}:{line_number}: {exc}") from exc

            seed = int(result["seed"])
            if seed < seed_start or seed >= seed_end or seed in completed:
                continue
            stats.add_result(result)
            completed.add(seed)
    return completed


def run_benchmark(args: argparse.Namespace) -> BenchmarkStats:
    ctx = mp.get_context("spawn")
    result_queue = ctx.Queue()
    counter = ctx.Value("Q", args.seed_start)
    lock = ctx.Lock()
    end_seed = args.seed_start + args.games
    stats = BenchmarkStats(expected_games=args.games, slow_limit=args.slow_limit)
    jsonl_path = args.out_dir / "games.jsonl"
    completed_seeds = (
        load_existing_jsonl(jsonl_path, stats, args.seed_start, end_seed)
        if args.resume
        else set()
    )
    finished_seeds = set(completed_seeds)

    workers: dict[int, mp.Process] = {}
    worker_spawned_at: dict[int, float] = {}
    in_flight: dict[int, dict[str, Any]] = {}
    next_worker_id = 1

    def can_spawn() -> bool:
        return int(counter.value) < end_seed and stats.finished < args.games

    def spawn_worker() -> None:
        nonlocal next_worker_id
        worker_id = next_worker_id
        next_worker_id += 1
        process = ctx.Process(
            target=worker_main,
            args=(
                worker_id,
                counter,
                lock,
                end_seed,
                result_queue,
                args.hero_selection,
                args.hero_ids,
                args.hero_pool,
                completed_seeds,
                args.max_turns,
                not args.no_anomaly,
                args.include_board_cards,
                not args.no_decisions,
                args.policy,
                args.policy_weights_data,
                args.validate_mode,
                args.validation_failures_dir,
                args.validation_max_failures,
            ),
        )
        process.start()
        workers[worker_id] = process
        worker_spawned_at[worker_id] = time.perf_counter()

    if stats.finished >= args.games:
        return stats

    for _ in range(min(args.workers, args.games)):
        spawn_worker()

    jsonl_file = None
    if args.keep_jsonl:
        mode = "a" if args.resume else "w"
        jsonl_file = jsonl_path.open(mode, encoding="utf-8")

    started_at = time.perf_counter()
    last_heartbeat_at = started_at

    def write_jsonl_result(result: dict[str, Any]) -> None:
        if jsonl_file is None:
            return
        jsonl_file.write(json.dumps(result, sort_keys=True) + "\n")
        jsonl_file.flush()

    def print_heartbeat(now: float) -> None:
        active = ", ".join(
            f"w{worker_id}:seed={info['seed']} elapsed={now - info['started_at']:.1f}s"
            for worker_id, info in sorted(in_flight.items())
        )
        idle = ", ".join(
            f"w{worker_id}:elapsed={now - worker_spawned_at.get(worker_id, now):.1f}s"
            for worker_id in sorted(workers)
            if worker_id not in in_flight
        )
        print(
            "heartbeat "
            f"finished={stats.finished}/{args.games} ok={stats.succeeded} "
            f"failed={stats.failed} timeout={stats.timed_out} "
            f"workers={len(workers)} next_seed={int(counter.value)} "
            f"in_flight=[{active or 'none'}] idle=[{idle or 'none'}]",
            flush=True,
        )

    try:
        while stats.finished < args.games:
            now = time.perf_counter()
            try:
                event = result_queue.get(timeout=0.25)
            except queue.Empty:
                event = None

            if event is not None:
                event_type = event.get("type")
                worker_id = event.get("worker_id")
                if event_type == "ready":
                    pass
                elif event_type == "done":
                    process = workers.pop(worker_id, None)
                    worker_spawned_at.pop(worker_id, None)
                    if process is not None:
                        process.join(timeout=0.2)
                        if process.is_alive():
                            terminate_process(process)
                elif event_type == "start":
                    in_flight[worker_id] = {"seed": event["seed"], "started_at": time.perf_counter()}
                elif event_type == "result":
                    in_flight.pop(worker_id, None)
                    result = event["result"]
                    if worker_id is not None:
                        result["worker_id"] = worker_id
                    stats.add_result(result)
                    finished_seeds.add(int(result["seed"]))
                    write_jsonl_result(result)
                    print_progress(stats, started_at, args.progress_every)
                elif event_type == "error":
                    in_flight.pop(worker_id, None)
                    if event.get("seed") is not None:
                        finished_seeds.add(int(event["seed"]))
                    stats.add_error(
                        seed=event.get("seed"),
                        error_type=event.get("error_type", "Error"),
                        message=event.get("message", ""),
                        tb=event.get("traceback", ""),
                        details=_validation_event_details(event),
                    )
                    print_progress(stats, started_at, args.progress_every)
                elif event_type == "fatal":
                    stats.add_error(
                        seed=None,
                        error_type=event.get("error_type", "WorkerFatal"),
                        message=event.get("message", ""),
                        tb=event.get("traceback", ""),
                        kind="worker_crash",
                        details=_validation_event_details(event),
                    )
                    if worker_id in workers:
                        terminate_process(workers.pop(worker_id))
                    worker_spawned_at.pop(worker_id, None)
                    print_progress(stats, started_at, args.progress_every)

            for worker_id, info in list(in_flight.items()):
                if args.game_timeout_seconds <= 0:
                    continue
                if now - info["started_at"] <= args.game_timeout_seconds:
                    continue
                process = workers.pop(worker_id, None)
                if process is not None:
                    terminate_process(process)
                worker_spawned_at.pop(worker_id, None)
                in_flight.pop(worker_id, None)
                print(
                    f"timeout seed={info['seed']} elapsed={now - info['started_at']:.3f}s",
                    flush=True,
                )
                retry_event = None
                for _attempt in range(int(getattr(args, "timeout_retries", 0) or 0)):
                    retry_event = retry_timed_out_seed(ctx, info["seed"], args)
                    if retry_event.get("type") == "result":
                        break
                if retry_event is not None and retry_event.get("type") == "result":
                    result = retry_event["result"]
                    stats.add_result(result)
                    finished_seeds.add(int(result["seed"]))
                    write_jsonl_result(result)
                elif retry_event is not None and retry_event.get("type") == "error":
                    if retry_event.get("seed") is not None:
                        finished_seeds.add(int(retry_event["seed"]))
                    stats.add_error(
                        seed=retry_event.get("seed"),
                        error_type=retry_event.get("error_type", "Error"),
                        message=retry_event.get("message", ""),
                        tb=retry_event.get("traceback", ""),
                        details=_validation_event_details(retry_event),
                    )
                elif retry_event is not None and retry_event.get("type") == "worker_crash":
                    if retry_event.get("seed") is not None:
                        finished_seeds.add(int(retry_event["seed"]))
                    stats.add_error(
                        seed=retry_event.get("seed"),
                        error_type=retry_event.get("error_type", "WorkerFatal"),
                        message=retry_event.get("message", ""),
                        tb=retry_event.get("traceback", ""),
                        kind="worker_crash",
                        details=_validation_event_details(retry_event),
                    )
                else:
                    message = f"game exceeded {args.game_timeout_seconds:.3f}s"
                    if retry_event is not None and retry_event.get("message"):
                        message = retry_event["message"]
                    finished_seeds.add(int(info["seed"]))
                    stats.add_error(
                        seed=info["seed"],
                        error_type="Timeout",
                        message=message,
                        tb="",
                        kind="timeout",
                    )
                print_progress(stats, started_at, args.progress_every)
                if can_spawn():
                    spawn_worker()

            for worker_id, process in list(workers.items()):
                if process.is_alive():
                    continue
                process.join(timeout=0.2)
                workers.pop(worker_id, None)
                worker_spawned_at.pop(worker_id, None)
                if worker_id in in_flight:
                    if process.exitcode == 0:
                        # The process can exit before its Queue feeder has delivered the
                        # final result event. Keep the seed in-flight so the queued
                        # result can be consumed; the normal timeout path will retry it
                        # if no result arrives.
                        continue
                    seed = in_flight.pop(worker_id)["seed"]
                    finished_seeds.add(int(seed))
                    stats.add_error(
                        seed=seed,
                        error_type=f"ExitCode{process.exitcode}",
                        message="worker exited while a game was in flight",
                        tb="",
                        kind="worker_crash",
                    )
                    print_progress(stats, started_at, args.progress_every)
                if can_spawn():
                    spawn_worker()

            while len(workers) < args.workers and can_spawn():
                spawn_worker()

            heartbeat_seconds = float(getattr(args, "heartbeat_seconds", 0.0) or 0.0)
            if heartbeat_seconds > 0 and now - last_heartbeat_at >= heartbeat_seconds:
                print_heartbeat(now)
                last_heartbeat_at = now
    finally:
        if jsonl_file is not None:
            jsonl_file.close()
        for process in list(workers.values()):
            terminate_process(process)

    return stats


def pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def number(value: float) -> str:
    if isinstance(value, int):
        return f"{value:,}"
    return f"{value:,.3f}"


def bar(width: float, label: str) -> str:
    safe_label = html.escape(label)
    pct_width = max(0.0, min(100.0, width * 100.0))
    return (
        '<div class="bar">'
        f'<span style="width:{pct_width:.2f}%"></span>'
        f'<em>{safe_label}</em>'
        "</div>"
    )


def render_html(summary: dict[str, Any]) -> str:
    totals = summary["totals"]
    config = summary["config"]
    heroes = summary["heroes"]
    compositions = summary.get("compositions", [])
    combos = summary.get("combo_packages", [])
    decisions = summary.get("decisions", {})
    slow_games = summary["slow_games"]
    errors = summary["error_examples"]
    largest_minions = summary.get("largest_minions", {})
    if not isinstance(largest_minions, dict):
        largest_minions = {}

    def e(value: Any) -> str:
        return html.escape(str(value))

    hero_rows = []
    for row in heroes:
        placement_cells = []
        max_count = max(row["placements"].values()) if row["placements"] else 0
        for place in range(1, 9):
            count = row["placements"].get(str(place), 0)
            width = count / max_count if max_count else 0.0
            placement_cells.append(f"<td>{bar(width, str(count))}</td>")
        hero_rows.append(
            "<tr>"
            f"<td><strong>{e(row['name'])}</strong><small>{e(row['hero_id'])}</small></td>"
            f"<td>{number(row['games'])}</td>"
            f"<td>{row['avg_placement']:.2f}</td>"
            f"<td>{pct(row['win_rate'])}<small>{pct(row['win_ci95'][0])} - {pct(row['win_ci95'][1])}</small></td>"
            f"<td>{pct(row['top4_rate'])}<small>{pct(row['top4_ci95'][0])} - {pct(row['top4_ci95'][1])}</small></td>"
            f"<td>{row['avg_health']:.2f}</td>"
            f"<td>{row['avg_tier']:.2f}</td>"
            + "".join(placement_cells)
            + "</tr>"
        )

    composition_rows = []
    for row in compositions:
        placement_cells = []
        max_count = max(row["placements"].values()) if row["placements"] else 0
        for place in range(1, 9):
            count = row["placements"].get(str(place), 0)
            width = count / max_count if max_count else 0.0
            placement_cells.append(f"<td>{bar(width, str(count))}</td>")
        top_heroes = ", ".join(
            f"{hero_id} ({count})"
            for hero_id, count in list(row.get("hero_counts", {}).items())[:3]
        )
        tribe_items = sorted(
            row.get("tribe_counts", {}).items(),
            key=lambda item: (str(item[0]) == "all", -int(item[1]), str(item[0])),
        )
        tribes = ", ".join(
            f"{tribe} {count}"
            for tribe, count in tribe_items[:4]
        )
        composition_rows.append(
            "<tr>"
            f"<td><strong>{e(row['label'])}</strong><small>{e(row['key'])}</small></td>"
            f"<td>{number(row['games'])}</td>"
            f"<td>{row['avg_placement']:.2f}</td>"
            f"<td>{pct(row['win_rate'])}<small>{pct(row['win_ci95'][0])} - {pct(row['win_ci95'][1])}</small></td>"
            f"<td>{pct(row['top4_rate'])}<small>{pct(row['top4_ci95'][0])} - {pct(row['top4_ci95'][1])}</small></td>"
            f"<td>{row['avg_board_size']:.2f}</td>"
            f"<td><small>{e(top_heroes or 'n/a')}</small></td>"
            f"<td><small>{e(tribes or 'n/a')}</small></td>"
            + "".join(placement_cells)
            + "</tr>"
        )
    if not composition_rows:
        composition_rows = ['<tr><td colspan="16">No composition data recorded.</td></tr>']

    combo_rows = []
    for row in combos:
        placement_cells = []
        max_count = max(row["placements"].values()) if row["placements"] else 0
        for place in range(1, 9):
            count = row["placements"].get(str(place), 0)
            width = count / max_count if max_count else 0.0
            placement_cells.append(f"<td>{bar(width, str(count))}</td>")
        role_text = ", ".join(
            f"{role} {count}"
            for role, count in list(row.get("role_counts", {}).items())[:5]
        )
        card_text = ", ".join(
            f"{card_id} ({count})"
            for card_id, count in list(row.get("card_counts", {}).items())[:4]
        )
        comp_text = ", ".join(
            f"{key} ({count})"
            for key, count in list(row.get("composition_counts", {}).items())[:3]
        )
        combo_rows.append(
            "<tr>"
            f"<td><strong>{e(row['label'])}</strong><small>{e(row['key'])}</small></td>"
            f"<td>{number(row['games'])}</td>"
            f"<td>{row['avg_placement']:.2f}</td>"
            f"<td>{pct(row['win_rate'])}<small>{pct(row['win_ci95'][0])} - {pct(row['win_ci95'][1])}</small></td>"
            f"<td>{pct(row['top4_rate'])}<small>{pct(row['top4_ci95'][0])} - {pct(row['top4_ci95'][1])}</small></td>"
            f"<td>{float(row.get('avg_package_score', 0.0) or 0.0):.2f}</td>"
            f"<td><small>{e(role_text or 'n/a')}</small></td>"
            f"<td><small>{e(card_text or 'n/a')}</small></td>"
            f"<td><small>{e(comp_text or 'n/a')}</small></td>"
            + "".join(placement_cells)
            + "</tr>"
        )
    if not combo_rows:
        combo_rows = ['<tr><td colspan="17">No combo package data recorded.</td></tr>']

    slow_rows = [
        "<tr>"
        f"<td>{e(row['seed'])}</td>"
        f"<td>{float(row['seconds']):.3f}s</td>"
        f"<td>{e(row['turn'])}</td>"
        f"<td>{e(row['survivors'])}</td>"
        f"<td>{number(row.get('queue_truncations', 0))}</td>"
        "</tr>"
        for row in slow_games
    ]
    if not slow_rows:
        slow_rows = ['<tr><td colspan="5">No successful games recorded.</td></tr>']

    error_rows = []
    for row in errors:
        details = []
        if row.get("validation_phase"):
            details.append(f"phase: {row.get('validation_phase')}")
        if row.get("validation_failure_path"):
            details.append(f"snapshot: {row.get('validation_failure_path')}")
        if row.get("validation_errors"):
            details.append(f"violations: {len(row.get('validation_errors') or [])}")
        detail_html = f"<small>{e('; '.join(details))}</small>" if details else ""
        error_rows.append(
            "<tr>"
            f"<td>{e(row['kind'])}</td>"
            f"<td>{e(row['seed'])}</td>"
            f"<td>{e(row['error_type'])}</td>"
            f"<td>{e(row['message'])}{detail_html}</td>"
            "</tr>"
        )
    if not error_rows:
        error_rows = ['<tr><td colspan="4">No errors or timeouts.</td></tr>']

    strategy = summary.get("strategy", {})
    if not isinstance(strategy, dict):
        strategy = build_strategy(summary)

    strategy_caveats = []
    for row in strategy.get("caveats", []):
        strategy_caveats.append(
            f"<li><span>{e(row.get('level', 'note'))}</span><strong>{e(row.get('message', ''))}</strong></li>"
        )
    if not strategy_caveats:
        strategy_caveats = ['<li><span>Status</span><strong>No strategy caveats beyond normal simulator limits.</strong></li>']

    strategy_hero_rows = []
    for row in strategy.get("hero_tiers", [])[:20]:
        strategy_hero_rows.append(
            "<tr>"
            f"<td><strong class=\"tier\">{e(row.get('tier', ''))}</strong></td>"
            f"<td><strong>{e(row.get('name', ''))}</strong><small>{e(row.get('hero_id', ''))}</small></td>"
            f"<td>{number(row.get('games', 0))}</td>"
            f"<td>{float(row.get('avg_placement', 0.0) or 0.0):.2f}</td>"
            f"<td>{pct(row.get('top4_rate', 0.0))}</td>"
            f"<td>{pct(row.get('win_rate', 0.0))}</td>"
            f"<td>{e(row.get('confidence', 'n/a'))}</td>"
            f"<td><small>{e(row.get('recommendation', ''))}</small></td>"
            "</tr>"
        )
    if not strategy_hero_rows:
        strategy_hero_rows = ['<tr><td colspan="8">No hero strategy rows.</td></tr>']

    strategy_comp_rows = []
    for row in strategy.get("composition_lines", [])[:20]:
        caveat_text = "; ".join(str(item) for item in row.get("caveats", []))
        tribe_text = ", ".join(
            f"{tribe} {count}"
            for tribe, count in row.get("tribes", {}).items()
        )
        strategy_comp_rows.append(
            "<tr>"
            f"<td><strong class=\"tier\">{e(row.get('tier', ''))}</strong></td>"
            f"<td><strong>{e(row.get('label', ''))}</strong><small>{e(tribe_text or row.get('key', ''))}</small></td>"
            f"<td>{number(row.get('games', 0))}</td>"
            f"<td>{float(row.get('avg_placement', 0.0) or 0.0):.2f}</td>"
            f"<td>{pct(row.get('top4_rate', 0.0))}</td>"
            f"<td>{pct(row.get('win_rate', 0.0))}</td>"
            f"<td>{e(row.get('confidence', 'n/a'))}</td>"
            f"<td><small>{e(caveat_text or row.get('recommendation', ''))}</small></td>"
            "</tr>"
        )
    if not strategy_comp_rows:
        strategy_comp_rows = ['<tr><td colspan="8">No composition strategy rows.</td></tr>']

    strategy_combo_rows = []
    for row in strategy.get("combo_lines", [])[:20]:
        caveat_text = "; ".join(str(item) for item in row.get("caveats", []))
        role_text = ", ".join(
            f"{role} {count}"
            for role, count in row.get("roles", {}).items()
        )
        card_text = ", ".join(
            f"{card_id} {count}"
            for card_id, count in row.get("top_cards", {}).items()
        )
        strategy_combo_rows.append(
            "<tr>"
            f"<td><strong class=\"tier\">{e(row.get('tier', ''))}</strong></td>"
            f"<td><strong>{e(row.get('label', ''))}</strong><small>{e(role_text or row.get('key', ''))}</small></td>"
            f"<td>{number(row.get('games', 0))}</td>"
            f"<td>{float(row.get('avg_placement', 0.0) or 0.0):.2f}</td>"
            f"<td>{pct(row.get('top4_rate', 0.0))}</td>"
            f"<td>{pct(row.get('win_rate', 0.0))}</td>"
            f"<td>{float(row.get('avg_package_score', 0.0) or 0.0):.2f}</td>"
            f"<td>{e(row.get('confidence', 'n/a'))}</td>"
            f"<td><small>{e(caveat_text or row.get('recommendation', ''))}</small><small>{e(card_text or '')}</small></td>"
            "</tr>"
        )
    if not strategy_combo_rows:
        strategy_combo_rows = ['<tr><td colspan="9">No combo strategy rows.</td></tr>']

    strategy_curve_rows = []
    for row in strategy.get("turn_plan", []):
        strategy_curve_rows.append(
            "<tr>"
            f"<td>{e(row.get('label', ''))}</td>"
            f"<td>{e(row.get('turn', 'n/a'))}</td>"
            f"<td>{number(row.get('samples', 0))}</td>"
            f"<td><small>{e(row.get('recommendation', ''))}</small></td>"
            f"<td><small>{e(row.get('evidence', ''))}</small></td>"
            "</tr>"
        )
    for row in strategy.get("turn_pressure", [])[:6]:
        action_text = ", ".join(
            f"{action} {count}"
            for action, count in row.get("top_actions", {}).items()
        )
        strategy_curve_rows.append(
            "<tr>"
            f"<td>Turn {e(row.get('turn', 'n/a'))}</td>"
            f"<td>{e(row.get('turn', 'n/a'))}</td>"
            f"<td>{number(row.get('total_actions', 0))}</td>"
            f"<td><small>{e(row.get('signal', ''))}</small></td>"
            f"<td><small>{e(action_text or 'n/a')}</small></td>"
            "</tr>"
        )
    if not strategy_curve_rows:
        strategy_curve_rows = ['<tr><td colspan="5">No decision/curve strategy rows recorded.</td></tr>']

    cards = [
        ("Finished", number(totals["finished"])),
        ("Succeeded", number(totals["succeeded"])),
        ("Failed", number(totals["failed"])),
        ("Timed out", number(totals["timed_out"])),
        ("Validation fails", number(totals.get("validation_failures", 0))),
        ("Queue trunc.", number(totals.get("queue_truncations", 0))),
        ("Trunc. games", number(totals.get("games_with_queue_truncation", 0))),
        ("Games/sec", f"{totals['games_per_second']:.2f}"),
        ("Avg game", f"{totals['avg_game_seconds']:.3f}s"),
    ]
    card_html = "".join(
        f'<section class="metric"><span>{e(label)}</span><strong>{e(value)}</strong></section>'
        for label, value in cards
    )

    turn_items = "".join(
        f"<li><span>Turn {e(turn)}</span><strong>{number(count)}</strong></li>"
        for turn, count in summary["turn_counts"].items()
    )
    survivor_items = "".join(
        f"<li><span>{e(survivors)} survivor(s)</span><strong>{number(count)}</strong></li>"
        for survivors, count in summary["survivor_counts"].items()
    )
    decision_players = int(decisions.get("players", 0) or 0)
    decision_action_rows = []
    for action, count in decisions.get("actions", {}).items():
        per_player = float(count) / decision_players if decision_players else 0.0
        decision_action_rows.append(
            "<tr>"
            f"<td>{e(action)}</td>"
            f"<td>{number(count)}</td>"
            f"<td>{per_player:.2f}</td>"
            "</tr>"
        )
    if not decision_action_rows:
        decision_action_rows = ['<tr><td colspan="3">No decision data recorded.</td></tr>']

    turn_decision_rows = []
    for row in decisions.get("turns", [])[:20]:
        action_text = ", ".join(
            f"{action} {count}"
            for action, count in list(row.get("actions", {}).items())[:6]
        )
        turn_decision_rows.append(
            "<tr>"
            f"<td>{e(row['turn'])}</td>"
            f"<td>{number(row.get('players_with_actions', 0))}</td>"
            f"<td>{number(row.get('total_actions', 0))}</td>"
            f"<td>{row.get('avg_actions_per_active_player', 0.0):.2f}</td>"
            f"<td><small>{e(action_text or 'n/a')}</small></td>"
            "</tr>"
        )
    if not turn_decision_rows:
        turn_decision_rows = ['<tr><td colspan="5">No turn decision data recorded.</td></tr>']

    upgrade_rows = []
    for row in decisions.get("upgrade_curve", []):
        turn_text = ", ".join(
            f"T{turn}: {count}"
            for turn, count in list(row.get("turn_counts", {}).items())[:8]
        )
        upgrade_rows.append(
            "<tr>"
            f"<td>{e(row['tier'])}</td>"
            f"<td>{number(row.get('upgrades', 0))}</td>"
            f"<td>{e(row.get('most_common_turn', 'n/a'))}</td>"
            f"<td><small>{e(turn_text or 'n/a')}</small></td>"
            "</tr>"
        )
    if not upgrade_rows:
        upgrade_rows = ['<tr><td colspan="4">No tavern upgrades recorded.</td></tr>']

    placement_decision_rows = []
    for row in decisions.get("by_placement", []):
        action_text = ", ".join(
            f"{action} {count}"
            for action, count in list(row.get("actions", {}).items())[:5]
        )
        placement_decision_rows.append(
            "<tr>"
            f"<td>{e(row['placement'])}</td>"
            f"<td>{number(row.get('players', 0))}</td>"
            f"<td>{row.get('avg_actions_per_player', 0.0):.2f}</td>"
            f"<td>{row.get('avg_gold_spent', 0.0):.2f}</td>"
            f"<td><small>{e(action_text or 'n/a')}</small></td>"
            "</tr>"
        )

    metadata = summary.get("metadata", {}) if isinstance(summary.get("metadata"), dict) else {}
    git = metadata.get("git", {}) if isinstance(metadata.get("git"), dict) else {}
    python_meta = metadata.get("python", {}) if isinstance(metadata.get("python"), dict) else {}
    platform_meta = metadata.get("platform", {}) if isinstance(metadata.get("platform"), dict) else {}
    environment_meta = metadata.get("environment", {}) if isinstance(metadata.get("environment"), dict) else {}
    command = " ".join(str(part) for part in metadata.get("command", []) if part is not None)
    provenance_rows = [
        ("Generated", metadata.get("generated_at", "n/a")),
        ("Run kind", metadata.get("run_kind", "n/a")),
        ("Command", command or "n/a"),
        ("Working dir", metadata.get("cwd", "n/a")),
        ("Output dir", metadata.get("out_dir", "n/a")),
        ("Validation mode", config.get("validation_mode", "off")),
        ("Validation snapshots", config.get("validation_failures_dir") or "n/a"),
        ("PYTHONHASHSEED", environment_meta.get("PYTHONHASHSEED", "n/a") or "unset"),
        ("PYTHONUTF8", environment_meta.get("PYTHONUTF8", "n/a") or "unset"),
        ("Python", python_meta.get("executable", "n/a")),
        ("Python version", str(python_meta.get("version", "n/a")).splitlines()[0]),
        ("Platform", " ".join(str(part) for part in [
            platform_meta.get("system"),
            platform_meta.get("release"),
            platform_meta.get("machine"),
        ] if part)),
        ("Git commit", git.get("commit") or "unavailable"),
        ("Git branch", git.get("branch") or "unavailable"),
        ("Git dirty", "yes" if git.get("dirty") else "no"),
    ]
    if metadata.get("input_count") is not None:
        provenance_rows.append(("Merged inputs", number(int(metadata.get("input_count") or 0))))
    provenance_html = "".join(
        f"<li><span>{e(label)}</span><strong>{e(value)}</strong></li>"
        for label, value in provenance_rows
    )
    output_dir = metadata.get("out_dir") or "."
    summary_path = str(Path(output_dir) / "summary.json")
    sample_seed = int(config.get("seed_start", 0) or 0)
    inspect_out = str(Path("benchmark_runs") / f"inspect-seed-{sample_seed}")
    inspect_command = (
        ".\\.venv\\Scripts\\python.exe -B tools\\inspect_policy_game.py "
        f"--summary {summary_path} --seed {sample_seed} --focus-seat 1 "
        f"--out-dir {inspect_out}"
    )
    def inspect_minion_command(row: dict[str, Any]) -> str:
        seed = int(row.get("seed", sample_seed) or sample_seed)
        seat = int(row.get("seat", 1) or 1)
        card_id = str(row.get("card_id") or "")
        safe_card = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in card_id) or "card"
        inspect_out_dir = Path("benchmark_runs") / f"inspect-seed-{seed}-seat{seat}-{safe_card}"
        parts: list[Any] = [
            ".\\.venv\\Scripts\\python.exe",
            "-B",
            "tools\\inspect_policy_game.py",
            "--summary",
            summary_path,
            "--seed",
            seed,
            "--focus-seat",
            seat,
        ]
        if card_id:
            parts.extend(["--focus-card-id", card_id])
        parts.extend(["--out-dir", str(inspect_out_dir)])
        return " ".join(shell_arg(part) for part in parts)

    def intish(value: Any, fallback: int = 0) -> int:
        try:
            return int(value)
        except (TypeError, ValueError):
            return fallback

    def outlier_shape(atk: int, health: int) -> str:
        if atk >= max(1, health) * 2:
            return "Attack spike"
        if health >= max(1, atk) * 2:
            return "Health wall"
        return "Balanced giant"

    largest_minion_cards = []
    seen_outlier_cards = set()
    for label, key, limit in (
        ("Total stats", "stats", 12),
        ("Health", "health", 8),
        ("Attack", "attack", 8),
    ):
        for row in list(largest_minions.get(key, []) or [])[:limit]:
            atk = intish(row.get("atk"))
            health = intish(row.get("health"))
            stats = intish(row.get("stats"), atk + health)
            seed = intish(row.get("seed"), sample_seed)
            seat = intish(row.get("seat"), 1)
            position = intish(row.get("position"), -1)
            identity = (
                seed,
                seat,
                position,
                str(row.get("card_id") or ""),
                atk,
                health,
            )
            if identity in seen_outlier_cards:
                continue
            seen_outlier_cards.add(identity)

            command = inspect_minion_command(row)
            hero_name = str(row.get("hero_name") or "Unknown hero")
            hero_id = str(row.get("hero_id") or "")
            minion_name = str(row.get("name") or row.get("card_id") or "Unknown minion")
            card_id = str(row.get("card_id") or "")
            race = str(row.get("race") or "unknown")
            tier = intish(row.get("tier"))
            turn = intish(row.get("turn"))
            survivors = intish(row.get("survivors"))
            placement = intish(row.get("placement"))
            slot_text = f"Slot {position + 1}" if position >= 0 else "Slot n/a"
            golden_text = "Golden" if row.get("golden") else "Normal"
            source_text = outlier_shape(atk, health)
            game_text = (
                f"{hero_name}"
                f"{' / ' + hero_id if hero_id else ''}. "
                f"Finished place {placement}, turn {turn}, {survivors} survivor(s)."
            )
            largest_minion_cards.append(
                '<article class="outcome-card">'
                '<div class="outcome-top">'
                f'<span class="tag">{e(label)}</span>'
                f'<span class="tag muted">Seed {e(seed)} / Seat {e(seat)}</span>'
                '</div>'
                f'<h3>{e(minion_name)}</h3>'
                f'<div class="outcome-subline">{e(card_id)} | T{e(tier)} {e(race)} | {e(golden_text)} | {e(slot_text)}</div>'
                '<div class="stat-grid">'
                f'<div><span>Attack</span><strong>{number(atk)}</strong></div>'
                f'<div><span>Health</span><strong>{number(health)}</strong></div>'
                f'<div><span>Total</span><strong>{number(stats)}</strong></div>'
                '</div>'
                f'<div class="outcome-read">{e(source_text)}</div>'
                f'<p>{e(game_text)}</p>'
                '<details class="inspect-details">'
                '<summary>Replay exact game</summary>'
                f'<code>{e(command)}</code>'
                '</details>'
                '</article>'
            )
    if not largest_minion_cards:
        largest_minion_cards = ['<p class="empty-state">No final-board minion outliers recorded.</p>']

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>HSBRSIM Benchmark Report</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f6f7f9;
      --panel: #ffffff;
      --ink: #17202a;
      --muted: #647282;
      --line: #d9e0e7;
      --blue: #2f6fed;
      --green: #12805c;
      --amber: #b76100;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font: 14px/1.45 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    header {{
      padding: 28px 32px 20px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }}
    h1, h2 {{ margin: 0; letter-spacing: 0; }}
    h1 {{ font-size: 28px; }}
    h2 {{ font-size: 18px; margin-bottom: 14px; }}
    main {{ padding: 24px 32px 40px; }}
    .subline {{ color: var(--muted); margin-top: 6px; }}
    .metrics {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px;
      margin-bottom: 24px;
    }}
    .metric {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
    }}
    .metric span {{ display: block; color: var(--muted); font-size: 12px; }}
    .metric strong {{ display: block; margin-top: 4px; font-size: 24px; }}
    code {{ white-space: normal; overflow-wrap: anywhere; }}
    .grid {{
      display: grid;
      grid-template-columns: minmax(0, 2fr) minmax(260px, 1fr);
      gap: 18px;
      align-items: start;
    }}
    section.panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
      margin-bottom: 18px;
      overflow-x: auto;
    }}
    table {{ border-collapse: collapse; width: 100%; min-width: 860px; }}
    th, td {{
      border-bottom: 1px solid var(--line);
      padding: 9px 8px;
      text-align: right;
      vertical-align: middle;
      white-space: nowrap;
    }}
    th:first-child, td:first-child {{ text-align: left; }}
    th {{ color: var(--muted); font-size: 12px; font-weight: 650; }}
    td small {{ display: block; color: var(--muted); margin-top: 2px; }}
    .bar {{
      position: relative;
      min-width: 54px;
      height: 22px;
      border: 1px solid #dbe5ef;
      border-radius: 4px;
      overflow: hidden;
      background: #f8fafc;
    }}
    .bar span {{
      position: absolute;
      inset: 0 auto 0 0;
      background: color-mix(in srgb, var(--blue) 22%, white);
    }}
    .bar em {{
      position: relative;
      display: block;
      padding: 1px 5px;
      font-style: normal;
      color: var(--ink);
      text-align: right;
    }}
    ul.compact {{ list-style: none; padding: 0; margin: 0; }}
    ul.compact li {{
      display: flex;
      justify-content: space-between;
      gap: 14px;
      padding: 7px 0;
      border-bottom: 1px solid var(--line);
    }}
    ul.compact span {{ color: var(--muted); }}
    ul.compact strong {{
      min-width: 0;
      text-align: right;
      overflow-wrap: anywhere;
    }}
    .note {{
      color: var(--muted);
      margin: 10px 0 0;
      max-width: 920px;
    }}
    .tier {{
      display: inline-grid;
      min-width: 28px;
      min-height: 28px;
      place-items: center;
      border-radius: 6px;
      background: color-mix(in srgb, var(--blue) 14%, white);
      color: var(--blue);
      font-weight: 750;
    }}
    .outcome-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(270px, 1fr));
      gap: 14px;
      margin-top: 14px;
      overflow: visible;
    }}
    .outcome-card {{
      min-width: 0;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: #fbfcfe;
      padding: 14px;
    }}
    .outcome-top {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 6px;
    }}
    .tag {{
      display: inline-flex;
      align-items: center;
      min-height: 24px;
      padding: 2px 8px;
      border: 1px solid color-mix(in srgb, var(--blue) 24%, white);
      border-radius: 6px;
      background: color-mix(in srgb, var(--blue) 9%, white);
      color: var(--blue);
      font-size: 12px;
      font-weight: 750;
    }}
    .tag.muted {{
      border-color: var(--line);
      background: #f3f6f8;
      color: var(--muted);
    }}
    .outcome-card h3 {{
      margin: 12px 0 4px;
      font-size: 17px;
      line-height: 1.2;
    }}
    .outcome-subline {{
      color: var(--muted);
      font-size: 12px;
      overflow-wrap: anywhere;
    }}
    .stat-grid {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 8px;
      margin: 12px 0;
    }}
    .stat-grid div {{
      min-width: 0;
      border: 1px solid #e4ebf2;
      border-radius: 8px;
      background: #f5f8fb;
      padding: 10px;
    }}
    .stat-grid span {{
      display: block;
      color: var(--muted);
      font-size: 11px;
    }}
    .stat-grid strong {{
      display: block;
      margin-top: 2px;
      font-size: 20px;
      line-height: 1.1;
      overflow-wrap: anywhere;
    }}
    .outcome-read {{
      color: var(--green);
      font-weight: 750;
    }}
    .outcome-card p {{
      margin: 6px 0 0;
      color: var(--muted);
    }}
    .inspect-details {{
      margin-top: 12px;
      padding-top: 10px;
      border-top: 1px solid var(--line);
    }}
    .inspect-details summary {{
      cursor: pointer;
      color: var(--blue);
      font-weight: 750;
    }}
    .inspect-details code {{
      display: block;
      margin-top: 8px;
      padding: 10px;
      border-radius: 6px;
      background: #f1f5f9;
      color: #293644;
    }}
    .empty-state {{
      margin: 0;
      color: var(--muted);
    }}
    @media (max-width: 900px) {{
      header, main {{ padding-left: 18px; padding-right: 18px; }}
      .grid {{ grid-template-columns: 1fr; }}
      h1 {{ font-size: 24px; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>HSBRSIM Benchmark Report</h1>
    <div class="subline">
      {number(config['games'])} requested games, seeds {e(config['seed_start'])} to {e(config['seed_end_exclusive'] - 1)},
      {e(config['workers'])} worker(s), max {e(config['max_turns'])} turns,
      heroes: {e(config['hero_selection'])} from {e(config['hero_pool_size'])},
      validation: {e(config.get('validation_mode', 'off'))}
    </div>
  </header>
  <main>
    <div class="metrics">{card_html}</div>
    <section class="panel">
      <h2>Provenance</h2>
      <ul class="compact">{provenance_html}</ul>
    </section>
    <section class="panel">
      <h2>Inspect A Seed</h2>
      <p class="note">Replay one game with turn snapshots, final boards, largest minions, actions, economy events, and buff provenance. Replace the seed and focus seat as needed.</p>
      <p><code>{e(inspect_command)}</code></p>
    </section>
    <section class="panel">
      <h2>Combat Outcome Outliers</h2>
      <p class="note">Largest final-board minions are grouped into readable outcome cards. Large stats are not automatically treated as bugs; open the replay command on any card to inspect the exact seed, seat, board, actions, and buff provenance.</p>
      <div class="outcome-grid">{''.join(largest_minion_cards)}</div>
    </section>
    <section class="panel">
      <h2>Strategy Summary</h2>
      <div class="grid">
        <section>
          <h2>Hero Tier List</h2>
          <table>
            <thead><tr><th>Tier</th><th>Hero</th><th>Games</th><th>Avg</th><th>Top 4</th><th>Win</th><th>Confidence</th><th>Recommendation</th></tr></thead>
            <tbody>{''.join(strategy_hero_rows)}</tbody>
          </table>
        </section>
        <section>
          <h2>Caveats</h2>
          <ul class="compact">{''.join(strategy_caveats)}</ul>
        </section>
      </div>
      <h2 style="margin-top:18px">Comp Lines</h2>
      <table>
        <thead><tr><th>Tier</th><th>Line</th><th>Finals</th><th>Avg</th><th>Top 4</th><th>Win</th><th>Confidence</th><th>Use</th></tr></thead>
        <tbody>{''.join(strategy_comp_rows)}</tbody>
      </table>
      <h2 style="margin-top:18px">Combo Lines</h2>
      <table>
        <thead><tr><th>Tier</th><th>Package</th><th>Finals</th><th>Avg</th><th>Top 4</th><th>Win</th><th>Score</th><th>Confidence</th><th>Use</th></tr></thead>
        <tbody>{''.join(strategy_combo_rows)}</tbody>
      </table>
      <h2 style="margin-top:18px">Curve And Pressure</h2>
      <table>
        <thead><tr><th>Signal</th><th>Turn</th><th>Samples</th><th>Recommendation</th><th>Evidence</th></tr></thead>
        <tbody>{''.join(strategy_curve_rows)}</tbody>
      </table>
      <p class="note">Strategy output is derived from this benchmark artifact and should be read with the caveats above.</p>
    </section>
    <section class="panel">
      <h2>Hero Results</h2>
      <table>
        <thead>
          <tr>
            <th>Hero</th><th>Games</th><th>Avg Place</th><th>Win</th><th>Top 4</th><th>Avg HP</th><th>Avg Tier</th>
            <th>1st</th><th>2nd</th><th>3rd</th><th>4th</th><th>5th</th><th>6th</th><th>7th</th><th>8th</th>
          </tr>
        </thead>
        <tbody>{''.join(hero_rows)}</tbody>
      </table>
      <p class="note">{e(summary['placement_note'])}</p>
    </section>
    <section class="panel">
      <h2>Composition Results</h2>
      <table>
        <thead>
          <tr>
            <th>Composition</th><th>Games</th><th>Avg Place</th><th>Win</th><th>Top 4</th><th>Avg Board</th>
            <th>Top Heroes</th><th>Tribes</th>
            <th>1st</th><th>2nd</th><th>3rd</th><th>4th</th><th>5th</th><th>6th</th><th>7th</th><th>8th</th>
          </tr>
        </thead>
        <tbody>{''.join(composition_rows)}</tbody>
      </table>
      <p class="note">{e(summary.get('composition_note', 'Composition data was not present in this summary.'))}</p>
    </section>
    <section class="panel">
      <h2>Combo Package Results</h2>
      <table>
        <thead>
          <tr>
            <th>Package</th><th>Finals</th><th>Avg Place</th><th>Win</th><th>Top 4</th><th>Avg Score</th>
            <th>Roles</th><th>Cards</th><th>Comps</th>
            <th>1st</th><th>2nd</th><th>3rd</th><th>4th</th><th>5th</th><th>6th</th><th>7th</th><th>8th</th>
          </tr>
        </thead>
        <tbody>{''.join(combo_rows)}</tbody>
      </table>
      <p class="note">{e(summary.get('combo_note', 'Combo package data was not present in this summary.'))}</p>
    </section>
    <section class="panel">
      <h2>Decision Profile</h2>
      <div class="grid">
        <section>
          <h2>Action Mix</h2>
          <table>
            <thead><tr><th>Action</th><th>Total</th><th>Per Player</th></tr></thead>
            <tbody>{''.join(decision_action_rows)}</tbody>
          </table>
        </section>
        <section>
          <h2>Upgrade Curve</h2>
          <table>
            <thead><tr><th>Tier</th><th>Upgrades</th><th>Common Turn</th><th>Turn Counts</th></tr></thead>
            <tbody>{''.join(upgrade_rows)}</tbody>
          </table>
        </section>
      </div>
      <table>
        <thead><tr><th>Turn</th><th>Players</th><th>Actions</th><th>Avg Actions</th><th>Top Actions</th></tr></thead>
        <tbody>{''.join(turn_decision_rows)}</tbody>
      </table>
      <table>
        <thead><tr><th>Placement</th><th>Players</th><th>Avg Actions</th><th>Avg Gold Spent</th><th>Top Actions</th></tr></thead>
        <tbody>{''.join(placement_decision_rows)}</tbody>
      </table>
      <p class="note">{e(summary.get('decision_note', 'Decision data was not present in this summary.'))}</p>
    </section>
    <div class="grid">
      <section class="panel">
        <h2>Slowest Games</h2>
        <table>
          <thead><tr><th>Seed</th><th>Seconds</th><th>Turn</th><th>Survivors</th><th>Queue trunc.</th></tr></thead>
          <tbody>{''.join(slow_rows)}</tbody>
        </table>
      </section>
      <section class="panel">
        <h2>Turn Counts</h2>
        <ul class="compact">{turn_items}</ul>
        <h2 style="margin-top:18px">Survivors</h2>
        <ul class="compact">{survivor_items}</ul>
      </section>
    </div>
    <section class="panel">
      <h2>Errors</h2>
      <table>
        <thead><tr><th>Kind</th><th>Seed</th><th>Type</th><th>Message</th></tr></thead>
        <tbody>{''.join(error_rows)}</tbody>
      </table>
    </section>
  </main>
</body>
</html>
"""


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be zero or greater")
    return parsed


def load_policy_weights(path: Path | None) -> dict[str, float] | None:
    if path is None:
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    weights = payload.get("weights", payload) if isinstance(payload, dict) else {}
    if not isinstance(weights, dict):
        raise ValueError(f"Policy weights file must contain an object: {path}")
    return {str(key): float(value) for key, value in weights.items()}


def parse_args(argv: list[str]) -> argparse.Namespace:
    default_workers = max(1, (os.cpu_count() or 2) - 1)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    parser = argparse.ArgumentParser(description="Run deterministic HSBRSIM game benchmarks.")
    parser.add_argument("--games", type=positive_int, default=100)
    parser.add_argument("--seed-start", type=int, default=0)
    parser.add_argument("--max-turns", type=positive_int, default=50)
    parser.add_argument("--workers", type=positive_int, default=default_workers)
    parser.add_argument("--game-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--timeout-retries", type=int, default=0)
    parser.add_argument("--out-dir", type=Path, default=Path("benchmark_runs") / timestamp)
    parser.add_argument("--hero-ids", nargs=8, default=DEFAULT_HERO_IDS)
    parser.add_argument("--hero-selection", choices=["fixed", "rotate", "sample"], default="fixed")
    parser.add_argument(
        "--policy",
        choices=["strategic", "smart", "undead-focus", "greedy"],
        default="strategic",
        help="Recruit-phase bot policy. 'strategic' is the card/tribe/economy baseline; 'smart' adds 1-step lookahead + triple setup + smart refresh; 'undead-focus' probes the high-scaling Undead package; 'greedy' is the old stat-first bot.",
    )
    parser.add_argument(
        "--policy-weights",
        type=Path,
        default=None,
        help="Optional JSON weights produced by tools\\train_self_play.py for the strategic policy.",
    )
    parser.add_argument("--hero-pool-file", type=Path, default=None)
    parser.add_argument("--real-only", action="store_true", help="Exclude EXAMPLE/TOKEN/BGDUO IDs from benchmark hero pools.")
    parser.add_argument("--no-anomaly", action="store_true")
    parser.add_argument(
        "--include-board-cards",
        action="store_true",
        help="Include detailed final board card rows in per-game payloads and JSONL.",
    )
    parser.add_argument(
        "--no-decisions",
        action="store_true",
        help="Disable benchmark decision event recording for faster hero/composition runs.",
    )
    parser.add_argument("--keep-jsonl", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--progress-every", type=int, default=100)
    parser.add_argument("--heartbeat-seconds", type=float, default=0.0)
    parser.add_argument("--slow-limit", type=positive_int, default=25)
    parser.add_argument(
        "--validate-mode",
        choices=VALIDATION_MODES,
        default="off",
        help=(
            "Runtime invariant validation: off disables checks; end checks finished games; "
            "turn checks after every turn and at end; action checks after every queue drain and at end."
        ),
    )
    parser.add_argument(
        "--validation-failures-dir",
        type=Path,
        default=None,
        help="Directory for invariant failure JSON snapshots. Defaults to OUT_DIR\\validation_failures when validation is enabled.",
    )
    parser.add_argument(
        "--validation-max-failures",
        type=non_negative_int,
        default=20,
        help="Maximum validation failure JSON snapshots to write. Use 0 to disable snapshot files.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    if args.resume:
        args.keep_jsonl = True
    args.policy_weights_data = load_policy_weights(args.policy_weights)
    if args.policy not in ("strategic", "smart", "undead-focus") and args.policy_weights_data is not None:
        raise SystemExit("--policy-weights is only valid with --policy strategic, smart, or undead-focus")
    source_hero_pool = (
        list(args.hero_ids)
        if args.hero_selection == "fixed" and args.hero_pool_file is None
        else load_hero_pool(args.hero_pool_file)
    )
    args.excluded_hero_pool_ids = inactive_benchmark_ids(source_hero_pool) if args.real_only else []
    if args.real_only and args.hero_selection == "fixed" and args.excluded_hero_pool_ids:
        raise SystemExit(
            "--real-only fixed hero runs cannot include inactive/test hero ids: "
            + ", ".join(args.excluded_hero_pool_ids)
        )
    args.hero_pool = [card_id for card_id in source_hero_pool if is_real_benchmark_card_id(card_id)] if args.real_only else source_hero_pool
    args.hero_pool_source_size = len(source_hero_pool)
    if len(args.hero_pool) < 8:
        raise SystemExit(f"Hero pool must contain at least 8 active real hero ids; got {len(args.hero_pool)}")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    if args.validate_mode != "off" and args.validation_failures_dir is None:
        args.validation_failures_dir = args.out_dir / "validation_failures"
    if args.validation_failures_dir is not None:
        args.validation_failures_dir = Path(args.validation_failures_dir)
        if args.validate_mode != "off" and args.validation_max_failures > 0:
            args.validation_failures_dir.mkdir(parents=True, exist_ok=True)

    started = time.perf_counter()
    stats = run_benchmark(args)
    wall_seconds = time.perf_counter() - started
    summary = stats.to_dict(args, wall_seconds)

    summary_path = args.out_dir / "summary.json"
    html_path = args.out_dir / "index.html"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    html_path.write_text(render_html(summary), encoding="utf-8")

    print(f"wrote {summary_path}", flush=True)
    print(f"wrote {html_path}", flush=True)
    print(
        f"finished={summary['totals']['finished']} succeeded={summary['totals']['succeeded']} "
        f"failed={summary['totals']['failed']} timed_out={summary['totals']['timed_out']} "
        f"rate={summary['totals']['games_per_second']:.2f}/s",
        flush=True,
    )
    return 0 if stats.failed == 0 and stats.timed_out == 0 and stats.worker_crashes == 0 else 1


if __name__ == "__main__":
    mp.freeze_support()
    raise SystemExit(main())
