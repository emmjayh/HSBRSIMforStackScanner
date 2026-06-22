"""Shared combo package detection for policy scoring and benchmark reports."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Any

from hsrl.core.enums import CardType, GameTag, Race


@dataclass(frozen=True)
class ComboPackage:
    key: str
    label: str
    tribes: tuple[Race, ...]
    anchor_terms: tuple[str, ...]
    payoff_terms: tuple[str, ...]
    enabler_terms: tuple[str, ...]
    fuel_terms: tuple[str, ...]
    support_terms: tuple[str, ...] = ()


COMBO_PACKAGES: tuple[ComboPackage, ...] = (
    ComboPackage(
        key="deathrattle_chain",
        label="Deathrattle Chain",
        tribes=(Race.BEAST, Race.MECH, Race.UNDEAD),
        anchor_terms=(
            "your deathrattles trigger",
            "trigger your left-most deathrattle",
            "trigger the deathrattle",
            "deathrattle twice",
            "deathrattle an extra",
            "titus",
            "rivendare",
            "monstrous macaw",
            "fish of n'zoth",
            "sky golem",
            "rylak",
        ),
        payoff_terms=(
            "deathrattle: for the rest of this combat",
            "deathrattle: summon",
            "deathrattle: give",
            "deathrattle: your",
            "died this combat",
            "goldrinn",
            "leapfrogger",
            "kangor",
        ),
        enabler_terms=(
            "reborn",
            "summon",
            "avenge",
            "rally",
            "taunt",
        ),
        fuel_terms=(
            "deathrattle",
            "reborn",
            "summon",
        ),
    ),
    ComboPackage(
        key="blood_gem_engine",
        label="Blood Gem Engine",
        tribes=(Race.QUILBOAR,),
        anchor_terms=(
            "blood gems give an extra",
            "blood gems played from your hand cast",
            "plays two blood gems",
            "plays a blood gem on all",
            "plays a permanent blood gem",
            "charlga",
            "roogug",
            "darkgaze",
        ),
        payoff_terms=(
            "after a blood gem is played",
            "whenever a blood gem is played",
            "repeat for each bonus keyword",
            "divine shield",
        ),
        enabler_terms=(
            "get a blood gem",
            "blood gem",
            "quilboar",
            "taunt",
            "reborn",
        ),
        fuel_terms=(
            "rally",
            "deathrattle",
            "sell this",
            "after you play a quilboar",
        ),
    ),
    ComboPackage(
        key="tavern_spell_engine",
        label="Tavern Spell Engine",
        tribes=(Race.NAGA, Race.PIRATE),
        anchor_terms=(
            "your tavern spells give",
            "for each tavern spell",
            "spells that target friendly minions cast twice",
            "after you cast a tavern spell",
            "spellcraft spell is permanent",
            "spacefarer",
            "azerite",
        ),
        payoff_terms=(
            "has +",
            "give your minions",
            "double its stats",
            "improve your future",
        ),
        enabler_terms=(
            "get a random tavern spell",
            "get a tavern spell",
            "spellcraft",
            "cast a tavern spell",
            "refresh",
        ),
        fuel_terms=(
            "gain 1 gold",
            "costs less",
            "free refresh",
            "get a copy of the last tavern spell",
        ),
    ),
    ComboPackage(
        key="magnetic_engine",
        label="Magnetic Engine",
        tribes=(Race.MECH,),
        anchor_terms=(
            "magnetized this game",
            "magnetic mechs cost",
            "polarizing beatboxer",
            "accord-o-tron",
            "beatboxer",
            "magnetize",
        ),
        payoff_terms=(
            "your mechs have",
            "summon plain copies of your first",
            "deathrattle: summon an ancestral automaton",
            "can magnetize to",
        ),
        enabler_terms=(
            "magnetic",
            "get a random magnetic",
            "mech",
            "divine shield",
        ),
        fuel_terms=(
            "at the start of your turn",
            "refresh",
            "deathrattle",
        ),
    ),
    ComboPackage(
        key="murloc_battlecry",
        label="Murloc Battlecry Chain",
        tribes=(Race.MURLOC,),
        anchor_terms=(
            "battlecries trigger twice",
            "trigger battlecry",
            "brann",
            "murk-eye",
            "mrrglton",
        ),
        payoff_terms=(
            "give your other murlocs",
            "get a deepwater clan",
            "summon from your hand",
            "murlocs",
        ),
        enabler_terms=(
            "battlecry",
            "discover",
            "get a random murloc",
            "murloc",
        ),
        fuel_terms=(
            "add a",
            "get a",
            "battlecry",
        ),
    ),
    ComboPackage(
        key="demon_fodder_engine",
        label="Demon/Fodder Engine",
        tribes=(Race.DEMON,),
        anchor_terms=(
            "minion is consumed",
            "add a fodder",
            "next refreshes",
            "consume",
            "felbat",
            "wrath weaver",
        ),
        payoff_terms=(
            "minions in the tavern",
            "whenever this takes damage",
            "after you play a demon",
            "friendly demons",
        ),
        enabler_terms=(
            "demon",
            "fodder",
            "refresh",
            "health",
        ),
        fuel_terms=(
            "sell",
            "refresh",
            "tavern",
        ),
    ),
    ComboPackage(
        key="undead_reborn_swarm",
        label="Undead Reborn Swarm",
        tribes=(Race.UNDEAD,),
        anchor_terms=(
            "your undead have",
            "eternal knights",
            "skeletal strafer",
            "avenge",
            "reborn",
        ),
        payoff_terms=(
            "wherever",
            "summon an eternal knight",
            "summon it from your hand",
            "attacks immediately",
        ),
        enabler_terms=(
            "undead",
            "reborn",
            "deathrattle",
            "avenge",
        ),
        fuel_terms=(
            "summon",
            "deathrattle",
            "get a random undead",
        ),
    ),
)


def _clean_text(value: Any) -> str:
    text = str(value or "").lower()
    return (
        text.replace("<b>", "")
        .replace("</b>", "")
        .replace("<i>", "")
        .replace("</i>", "")
        .replace("_", " ")
        .replace("\n", " ")
    )


def _entity_text(entity: Any) -> str:
    return _clean_text(
        f"{entity.get_tag(GameTag.NAME, '')} "
        f"{entity.get_tag(GameTag.TEXT, '')} "
        f"{entity.get_tag(GameTag.CARD_ID, '')}"
    )


def _card_data_text(data: Any) -> str:
    return _clean_text(
        f"{getattr(data, 'name', '')} {getattr(data, 'text', '')} {getattr(data, 'id', '')}"
    )


def _entity_race(entity: Any) -> Race:
    race = getattr(entity, "race", None)
    if isinstance(race, Race):
        return race
    raw = entity.get_tag(GameTag.RACE, Race.NONE)
    try:
        return Race(raw)
    except ValueError:
        return Race.NONE


def _card_data_race(data: Any) -> Race:
    race = getattr(data, "race", Race.NONE)
    if isinstance(race, Race):
        return race
    try:
        return Race(race)
    except ValueError:
        return Race.NONE


def _has_any(text: str, terms: tuple[str, ...]) -> bool:
    return any(term in text for term in terms)


def package_roles_for_text(
    text: str,
    race: Race,
    card_type: CardType | None = None,
) -> dict[str, set[str]]:
    roles: dict[str, set[str]] = {}
    for package in COMBO_PACKAGES:
        package_roles: set[str] = set()
        tribe_fit = race in package.tribes or race == Race.ALL
        if _has_any(text, package.anchor_terms):
            package_roles.add("anchor")
        if _has_any(text, package.payoff_terms):
            package_roles.add("payoff")
        if _has_any(text, package.enabler_terms):
            package_roles.add("enabler")
        if _has_any(text, package.fuel_terms):
            package_roles.add("fuel")
        if _has_any(text, package.support_terms):
            package_roles.add("support")
        if tribe_fit:
            package_roles.add("tribe")
        if package_roles and card_type == CardType.TRINKET:
            package_roles.add("anchor")
        if package_roles:
            roles[package.key] = package_roles
    return roles


def package_roles_for_entity(entity: Any) -> dict[str, set[str]]:
    card_type = entity.get_tag(GameTag.CARDTYPE, CardType.INVALID)
    return package_roles_for_text(_entity_text(entity), _entity_race(entity), card_type)


def package_roles_for_card_data(data: Any) -> dict[str, set[str]]:
    return package_roles_for_text(
        _card_data_text(data),
        _card_data_race(data),
        getattr(data, "cardtype", CardType.INVALID),
    )


def _player_combo_entities(player: Any) -> list[Any]:
    return (
        list(getattr(player, "board", []) or [])
        + list(getattr(player, "hand", []) or [])
        + list(getattr(player, "trinkets", []) or [])
    )


def combo_state(player: Any) -> dict[str, dict[str, Any]]:
    state: dict[str, dict[str, Any]] = {
        package.key: {
            "key": package.key,
            "label": package.label,
            "score": 0.0,
            "roles": Counter(),
            "cards": Counter(),
        }
        for package in COMBO_PACKAGES
    }
    for entity in _player_combo_entities(player):
        if getattr(entity, "dead", False):
            continue
        roles_by_package = package_roles_for_entity(entity)
        card_id = entity.get_tag(GameTag.CARD_ID, "")
        for key, roles in roles_by_package.items():
            row = state[key]
            for role in roles:
                row["roles"][role] += 1
            if card_id:
                row["cards"][card_id] += 1
    for row in state.values():
        roles = row["roles"]
        row["score"] = (
            roles.get("anchor", 0) * 4.0
            + roles.get("payoff", 0) * 2.8
            + roles.get("enabler", 0) * 1.8
            + roles.get("fuel", 0) * 1.1
            + roles.get("support", 0) * 1.0
            + roles.get("tribe", 0) * 0.45
        )
    return state


def combo_state_trace(player: Any, limit: int = 4) -> list[dict[str, Any]]:
    rows = [
        row
        for row in combo_state(player).values()
        if float(row.get("score", 0.0) or 0.0) > 0
    ]
    rows.sort(key=lambda row: (-float(row["score"]), str(row["label"])))
    return [
        {
            "key": row["key"],
            "label": row["label"],
            "score": round(float(row["score"]), 3),
            "roles": dict(row["roles"].most_common()),
            "cards": dict(row["cards"].most_common(5)),
        }
        for row in rows[:limit]
    ]


def _combo_bonus_from_roles(
    roles_by_package: dict[str, set[str]],
    state: dict[str, dict[str, Any]],
) -> float:
    best = 0.0
    for key, roles in roles_by_package.items():
        row = state.get(key, {})
        counts: Counter = row.get("roles", Counter())
        existing = float(row.get("score", 0.0) or 0.0)
        bonus = 0.0
        if "anchor" in roles:
            bonus += 5.0 + min(existing, 12.0) * 0.35
        if "payoff" in roles:
            bonus += 2.5 + counts.get("anchor", 0) * 2.2 + counts.get("enabler", 0) * 0.7
        if "enabler" in roles:
            bonus += 1.4 + counts.get("anchor", 0) * 1.1 + counts.get("payoff", 0) * 0.8
        if "fuel" in roles:
            bonus += 0.9 + counts.get("anchor", 0) * 0.7 + counts.get("payoff", 0) * 0.4
        if "support" in roles:
            bonus += 0.7 + counts.get("anchor", 0) * 0.4
        if "tribe" in roles and existing >= 4.0:
            bonus += min(2.5, existing * 0.18)
        if existing <= 0 and roles & {"anchor", "payoff"}:
            bonus += 2.5
        best = max(best, bonus)
    return min(best, 16.0)


def combo_score_for_entity(entity: Any, player: Any) -> float:
    return _combo_bonus_from_roles(package_roles_for_entity(entity), combo_state(player))


def combo_score_for_card_data(data: Any, player: Any) -> float:
    return _combo_bonus_from_roles(package_roles_for_card_data(data), combo_state(player))


def combo_breakdown_for_entity(entity: Any, player: Any) -> dict[str, Any]:
    roles_by_package = package_roles_for_entity(entity)
    state = combo_state(player)
    rows = []
    for package in COMBO_PACKAGES:
        roles = roles_by_package.get(package.key)
        if not roles:
            continue
        current = state.get(package.key, {})
        rows.append(
            {
                "key": package.key,
                "label": package.label,
                "roles": sorted(roles),
                "state_score": round(float(current.get("score", 0.0) or 0.0), 3),
            }
        )
    rows.sort(key=lambda row: (-row["state_score"], row["label"]))
    return {"packages": rows}


def detect_combo_packages(entities: list[Any], limit: int = 5) -> list[dict[str, Any]]:
    class _PlayerView:
        board: list[Any]
        hand: list[Any]
        trinkets: list[Any]

    player_view = _PlayerView()
    player_view.board = list(entities)
    player_view.hand = []
    player_view.trinkets = []
    rows = [
        row
        for row in combo_state(player_view).values()
        if float(row.get("score", 0.0) or 0.0) >= 3.0
    ]
    rows.sort(key=lambda row: (-float(row["score"]), str(row["label"])))
    return [
        {
            "key": row["key"],
            "label": row["label"],
            "score": round(float(row["score"]), 3),
            "roles": dict(row["roles"].most_common()),
            "cards": dict(row["cards"].most_common(8)),
        }
        for row in rows[:limit]
    ]
