"""Helpers for registering generated Battlegrounds cards from local data."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Optional

from hsrl.core.enums import CardType, DBF_RACE_TO_ENUM, GameTag, Race, Rarity, Zone


_DATA_DIR = Path(__file__).resolve().parents[2] / "data"

_CARD_TYPE_MAP = {
    4: CardType.MINION,
    5: CardType.SPELL,
    10: CardType.HERO_POWER,
    42: CardType.SPELL,
    44: CardType.TRINKET,
}

_CURRENT_DATA_OVERRIDES = {
    "BG32_833",    # Current Slumber Sorcerer supersedes an old trinket token.
    "BG32_833_G",
}

_TEXT_KEYWORDS = (
    ("<b>Taunt</b>", GameTag.TAUNT),
    ("<b>Divine Shield</b>", GameTag.DIVINE_SHIELD),
    ("<b>Reborn</b>", GameTag.REBORN),
    ("<b>Windfury</b>", GameTag.WINDFURY),
    ("<b>Venomous", GameTag.VENOMOUS),
    ("<b>Poisonous", GameTag.POISONOUS),
    ("<b>Magnetic</b>", GameTag.MAGNETIC),
    ("<b>Deathrattle", GameTag.DEATHRATTLE),
    ("<b>Battlecry", GameTag.BATTLECRY),
    ("<b>Avenge", GameTag.Avenge),
    ("<b>Rally", GameTag.RALLY),
    ("<b>Start of Combat", GameTag.START_OF_COMBAT),
    ("At the end of your turn", GameTag.END_OF_TURN),
    ("At the start of your turn", GameTag.START_OF_TURN),
    ("Also damages adjacent", GameTag.CLEAVE),
)


@lru_cache(maxsize=1)
def bg_cards_by_id() -> dict[str, dict]:
    with open(_DATA_DIR / "bg_cards.json", encoding="utf-8") as f:
        return {card["id"]: card for card in json.load(f)}


def _lookup_script_class(cardtype: CardType, card_id: str):
    if cardtype == CardType.MINION:
        from hsrl.cards.minions.scripts import SCRIPT_REGISTRY
        return SCRIPT_REGISTRY.get(card_id)
    if cardtype == CardType.SPELL:
        from hsrl.cards.spells.scripts import SPELL_SCRIPT_REGISTRY
        return SPELL_SCRIPT_REGISTRY.get(card_id)
    if cardtype == CardType.TRINKET:
        from hsrl.cards.trinkets.scripts import TRINKET_SCRIPT_REGISTRY
        return TRINKET_SCRIPT_REGISTRY.get(card_id)
    return None


def should_refresh_existing_bg_card(card_id: str) -> bool:
    """Return whether current bg_cards.json data should replace a stale local card."""
    return card_id in _CURRENT_DATA_OVERRIDES


def ensure_bg_card_registered(game, card_id: str, script_class=None):
    """Register a generated card from data/bg_cards.json if it is absent."""
    raw = bg_cards_by_id().get(card_id)
    existing = game.card_db.get(card_id)
    if existing is not None and not (raw is not None and should_refresh_existing_bg_card(card_id)):
        if script_class is None:
            script_class = _lookup_script_class(existing.cardtype, card_id)
        if existing.scripts is None and script_class is not None:
            existing.scripts = script_class
            game.card_db._scripts[card_id] = script_class
        return existing

    if raw is None:
        return existing

    cardtype = _CARD_TYPE_MAP.get(raw.get("card_type"))
    if cardtype is None:
        return None
    if script_class is None:
        script_class = _lookup_script_class(cardtype, card_id)

    text = raw.get("text") or ""
    tags = {}
    tags[GameTag.GENERATED_CARD] = True
    if raw.get("is_pool_minion"):
        tags["is_pool_minion"] = True
    if raw.get("is_pool_spell"):
        tags["is_pool_spell"] = True
    if raw.get("cost") is not None:
        tags[GameTag.COST] = raw["cost"]
    if raw.get("atk") is not None:
        tags[GameTag.BASE_ATK] = raw["atk"]
    if raw.get("health") is not None:
        tags[GameTag.BASE_HEALTH] = raw["health"]
    for needle, tag in _TEXT_KEYWORDS:
        if needle in text:
            tags[tag] = True
    if raw.get("venomous"):
        tags[GameTag.VENOMOUS] = True
    if raw.get("taunt"):
        tags[GameTag.TAUNT] = True
    if raw.get("divine_shield"):
        tags[GameTag.DIVINE_SHIELD] = True
    if raw.get("reborn"):
        tags[GameTag.REBORN] = True
    if raw.get("windfury"):
        tags[GameTag.WINDFURY] = True
    if raw.get("magnetic"):
        tags[GameTag.MAGNETIC] = True

    race = DBF_RACE_TO_ENUM.get(raw.get("card_race"), Race.NONE)
    tech_level = raw.get("tech_level") or 0
    game.card_db.register(
        card_id=card_id,
        name=raw.get("name", card_id),
        text=text,
        cardtype=cardtype,
        race=race,
        tech_level=tech_level,
        rarity=Rarity.COMMON,
        tags=tags,
        script_class=script_class,
    )
    return game.card_db.get(card_id)


def create_generated_entity(game, card_id: str, controller=None, zone: Zone = Zone.HAND):
    data = ensure_bg_card_registered(game, card_id)
    if data is None:
        return None
    if data.cardtype == CardType.MINION:
        entity = game.card_db.create_minion(card_id, game=game)
    elif data.cardtype == CardType.SPELL:
        entity = game.card_db.create_spell(card_id, game=game)
    elif data.cardtype == CardType.TRINKET:
        entity = game.card_db.create_trinket(card_id, game=game)
    else:
        return None
    entity.entity_id = game._next_entity_id
    game._next_entity_id += 1
    entity.controller = controller
    entity.zone = zone
    return entity
