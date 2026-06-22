#!/usr/bin/env python3
"""Run HSBRSIM combat samples for the StackScanner overlay.

Input is a JSON file with friendly/enemy board snapshots taken from Power.log.
Output is a compact JSON summary matching the overlay's combat result model.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import hsrl.cards.minions  # noqa: F401 - registers baseline scripts/cards
from hsrl.core.actions import BuffEnchantment
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Race
from hsrl.core.game import Game
from hsrl.core.player import Player

_BG_NAME_TO_ID: dict[str, str] | None = None


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _race(value: str) -> Race:
    normalized = (value or "").replace("_", "").replace(" ", "").upper()
    aliases = {
        "": Race.NONE,
        "NONE": Race.NONE,
        "INVALID": Race.NONE,
        "ALL": Race.ALL,
        "BEAST": Race.BEAST,
        "DEMON": Race.DEMON,
        "DRAGON": Race.DRAGON,
        "ELEMENTAL": Race.ELEMENTAL,
        "MECH": Race.MECH,
        "MECHANICAL": Race.MECH,
        "MURLOC": Race.MURLOC,
        "NAGA": Race.NAGA,
        "PIRATE": Race.PIRATE,
        "QUILBOAR": Race.QUILBOAR,
        "QUILLBOAR": Race.QUILBOAR,
        "UNDEAD": Race.UNDEAD,
    }
    return aliases.get(normalized, Race.NONE)


def _base_card_id(card: dict[str, Any]) -> str:
    card_id = str(card.get("cardId") or card.get("CardId") or "").strip()
    golden = bool(card.get("golden") or card.get("Golden"))
    if golden and card_id.endswith("_G"):
        return card_id[:-2]
    return card_id


def _bg_name_to_id() -> dict[str, str]:
    global _BG_NAME_TO_ID
    if _BG_NAME_TO_ID is not None:
        return _BG_NAME_TO_ID

    mapping: dict[str, str] = {}
    path = ROOT / "data" / "bg_cards.json"
    try:
        raw_cards = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        raw_cards = []

    for raw in raw_cards:
        if raw.get("card_type") != 4:
            continue
        card_id = str(raw.get("id") or "")
        name = str(raw.get("name") or "").strip().lower()
        if not card_id or not name or card_id.endswith("_G"):
            continue
        if not raw.get("is_pool_minion", False):
            continue
        mapping.setdefault(name, card_id)

    _BG_NAME_TO_ID = mapping
    return mapping


def _card_id_from_name(card: dict[str, Any]) -> str:
    name = str(card.get("name") or card.get("Name") or "").strip().lower()
    if not name:
        return ""
    return _bg_name_to_id().get(name, "")


def _make_player(game: Game, entity_id: int, tavern_tier: int) -> Player:
    player = Player(CARDS.get("EXAMPLE_VANILLA"), game=game)
    player.entity_id = entity_id
    player.health = 100
    player.armor = 0
    player.tavern_tier = max(1, min(7, tavern_tier))
    player.set_tag(GameTag.NAME, f"Overlay {entity_id}")
    return player


def _make_minion(game: Game, card: dict[str, Any], unknown: list[str]):
    card_id = _base_card_id(card)
    minion = game.create_minion(card_id) if card_id else None
    if minion is None:
        name_card_id = _card_id_from_name(card)
        if name_card_id and name_card_id != card_id:
            minion = game.create_minion(name_card_id)
            if minion is not None:
                card_id = name_card_id
    if minion is None:
        minion = game.create_minion("EXAMPLE_VANILLA")
        unknown.append(card_id or str(card.get("name") or card.get("Name") or "unknown"))
        minion.set_tag(GameTag.CARD_ID, card_id or "UNKNOWN")
        minion.set_tag(GameTag.NAME, str(card.get("name") or card.get("Name") or card_id or "Unknown"))
        minion.set_tag(GameTag.RACE, _race(str(card.get("race") or card.get("Race") or "")))

    tier = max(1, _as_int(card.get("tier", card.get("Tier")), minion.tech_level))

    minion.set_tag(GameTag.TECH_LEVEL, tier)
    if bool(card.get("golden") or card.get("Golden")):
        minion.set_tag(GameTag.GOLDEN, True)
    if bool(card.get("reborn") or card.get("Reborn")):
        minion.set_tag(GameTag.REBORN, True)
    if bool(card.get("taunt") or card.get("Taunt")):
        minion.set_tag(GameTag.TAUNT, True)
    if bool(card.get("divineShield") or card.get("DivineShield")):
        minion.set_tag(GameTag.DIVINE_SHIELD, True)
        minion.set_tag(GameTag.DIVINE_SHIELD_INTACT, True)
    if bool(card.get("deathrattle") or card.get("Deathrattle")):
        minion.set_tag(GameTag.DEATHRATTLE, True)
    if bool(card.get("poisonous") or card.get("Poisonous")):
        minion.set_tag(GameTag.POISONOUS, True)
    if bool(card.get("venomous") or card.get("Venomous")):
        minion.set_tag(GameTag.VENOMOUS, True)
    if bool(card.get("windfury") or card.get("Windfury")):
        minion.set_tag(GameTag.WINDFURY, True)
    if bool(card.get("cleave") or card.get("Cleave")):
        minion.set_tag(GameTag.CLEAVE, True)

    return minion


def _apply_snapshot_stats(minion, card: dict[str, Any]) -> None:
    """Force simulator minion stats to match the attack-start log snapshot."""
    attack = max(0, _as_int(card.get("attack", card.get("Attack")), minion.atk))
    health = max(1, _as_int(card.get("health", card.get("Health")), minion.health or minion.max_health))

    atk_delta = attack - minion.atk
    health_delta = health - minion.max_health
    if atk_delta or health_delta:
        minion.add_buff(BuffEnchantment(atk=atk_delta, health=health_delta))
    minion.health = health


def _clear_setup_actions(game: Game) -> None:
    """Discard recruit/on-summon actions; the log snapshot already includes them."""
    if hasattr(game, "_action_queue"):
        game._action_queue.clear()
    if hasattr(game, "_pending_targeted_queue"):
        game._pending_targeted_queue.clear()


def _disable_start_of_combat_replay(game: Game) -> None:
    """The overlay captures after SoC has resolved, so do not replay SoC."""
    game._trigger_start_of_combat = lambda board, player: None


def _damage_cap_for_turn(turn: int) -> int | None:
    if turn <= 0:
        return 15
    if turn <= 3:
        return 5
    if turn <= 7:
        return 10
    return 15


def _percentile(sorted_values: list[int], percentile: float) -> int:
    if not sorted_values:
        return 0
    index = round((len(sorted_values) - 1) * percentile)
    return sorted_values[max(0, min(len(sorted_values) - 1, index))]


def _build_game(request: dict[str, Any], seed: int, unknown: list[str]) -> tuple[Game, Player, Player]:
    game = Game([], seed=seed)
    game.card_db = CARDS
    game.init_pool()
    game.turn = max(1, _as_int(request.get("turn"), 8))
    damage_cap = request.get("damageCap", _damage_cap_for_turn(game.turn))
    if damage_cap is not None:
        game._get_damage_cap = lambda: max(0, _as_int(damage_cap))

    friendly_tier = _as_int(request.get("friendlyTavernTier"), 1)
    enemy_tier = _as_int(request.get("enemyTavernTier"), friendly_tier)
    friendly = _make_player(game, 1, friendly_tier)
    enemy = _make_player(game, 2, enemy_tier)
    game.players = [friendly, enemy]

    friendly_cards = request.get("friendly", [])
    enemy_cards = request.get("enemy", [])
    friendly_minions = []
    enemy_minions = []

    for card in friendly_cards:
        minion = _make_minion(game, card, unknown)
        game.summon(friendly, minion)
        friendly_minions.append((minion, card))
    for card in enemy_cards:
        minion = _make_minion(game, card, unknown)
        game.summon(enemy, minion)
        enemy_minions.append((minion, card))

    _clear_setup_actions(game)
    for minion, card in friendly_minions + enemy_minions:
        _apply_snapshot_stats(minion, card)
    _disable_start_of_combat_replay(game)

    return game, friendly, enemy


def _run_once(request: dict[str, Any], seed: int, unknown: list[str]) -> tuple[int, int]:
    game, friendly, enemy = _build_game(request, seed, unknown)
    friendly_health = friendly.health
    enemy_health = enemy.health
    game._run_combat(friendly, enemy)

    record = getattr(game, "combat_memory", {}).get(friendly.entity_id, {}).get(enemy.entity_id)
    if record is not None:
        if record.result > 0.5:
            return 1, max(0, _as_int(record.damage_dealt))
        if record.result < 0.5:
            return -1, max(0, _as_int(record.damage_taken))
        return 0, 0

    damage_dealt = enemy_health - enemy.health
    damage_taken = friendly_health - friendly.health
    if damage_dealt > damage_taken:
        return 1, damage_dealt
    if damage_taken > damage_dealt:
        return -1, damage_taken
    return 0, 0


def run(request: dict[str, Any]) -> dict[str, Any]:
    requested_iterations = max(1, min(500, _as_int(request.get("iterations"), 100)))
    base_seed = _as_int(request.get("seed"), 1337)
    wins = draws = losses = 0
    dealt_total = taken_total = 0
    net_damage: list[int] = []
    unknown: list[str] = []
    failures: list[str] = []

    for index in range(requested_iterations):
        try:
            result, damage = _run_once(request, base_seed + index, unknown)
        except Exception as exc:  # pragma: no cover - defensive adapter boundary
            failures.append(f"{type(exc).__name__}: {exc}")
            if len(failures) >= 5 and not net_damage:
                raise
            continue

        if result > 0:
            wins += 1
            dealt_total += damage
            net_damage.append(damage)
        elif result < 0:
            losses += 1
            taken_total += damage
            net_damage.append(-damage)
        else:
            draws += 1
            net_damage.append(0)

    iterations = len(net_damage)
    if iterations == 0:
        raise RuntimeError("No HSBRSIM combat samples completed.")

    ordered = sorted(net_damage)
    return {
        "engine": "HSBRSIM",
        "iterations": iterations,
        "requestedIterations": requested_iterations,
        "failedIterations": len(failures),
        "damageCap": request.get("damageCap", _damage_cap_for_turn(_as_int(request.get("turn"), 8))),
        "wins": wins,
        "draws": draws,
        "losses": losses,
        "winRate": wins / iterations,
        "drawRate": draws / iterations,
        "lossRate": losses / iterations,
        "avgDamageDealtOnWins": 0 if wins == 0 else dealt_total / wins,
        "avgDamageTakenOnLosses": 0 if losses == 0 else taken_total / losses,
        "expectedNetDamage": sum(net_damage) / iterations,
        "medianNetDamage": ordered[len(ordered) // 2],
        "minNetDamage": ordered[0],
        "p10NetDamage": _percentile(ordered, 0.10),
        "p25NetDamage": _percentile(ordered, 0.25),
        "p75NetDamage": _percentile(ordered, 0.75),
        "p90NetDamage": _percentile(ordered, 0.90),
        "maxNetDamage": ordered[-1],
        "unknownCards": sorted(set(unknown)),
        "errors": failures[:3],
    }


def serve() -> int:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue

        try:
            request = json.loads(line)
            print(json.dumps(run(request), separators=(",", ":")), flush=True)
        except Exception as exc:
            print(
                json.dumps({"engine": "HSBRSIM", "error": f"{type(exc).__name__}: {exc}"}),
                flush=True,
            )

    return 0


def main() -> int:
    if len(sys.argv) == 2 and sys.argv[1] == "--server":
        return serve()

    if len(sys.argv) != 2:
        print("usage: overlay_combat_sim.py <request.json>|--server", file=sys.stderr)
        return 2

    try:
        request = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
        print(json.dumps(run(request), separators=(",", ":")))
        return 0
    except Exception as exc:
        print(json.dumps({"engine": "HSBRSIM", "error": f"{type(exc).__name__}: {exc}"}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
