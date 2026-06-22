"""Timewarp pool actions for generated Battlegrounds cards."""

from __future__ import annotations

from typing import Iterable, Optional

from hsrl.core.actions import Action, MAX_HAND_SIZE, PendingChoice
from hsrl.core.enums import CardType, GameTag, Zone
from hsrl.core.generated_cards import (
    bg_cards_by_id,
    create_generated_entity,
    ensure_bg_card_registered,
)


def _normal_card_id(card_id: str) -> bool:
    if card_id.endswith("_G") or card_id.endswith("_Gt") or card_id.endswith("t"):
        return False
    return True


def timewarp_card_ids(
    game,
    warp: str,
    cost: Optional[int] = None,
    cardtypes: Iterable[CardType] = (CardType.MINION,),
) -> list[str]:
    """Return card IDs from the local Minor/Major Timewarp pool."""
    raw_type_by_cardtype = {
        CardType.MINION: 4,
        CardType.SPELL: 42,
    }
    allowed_raw_types = {raw_type_by_cardtype[t] for t in cardtypes}
    if warp == "minor":
        levels = {3}
    elif warp == "major":
        levels = {5}
    else:
        raise ValueError(f"unknown timewarp pool: {warp}")

    ids = []
    for card_id, raw in bg_cards_by_id().items():
        if raw.get("card_type") not in allowed_raw_types:
            continue
        if raw.get("tech_level") not in levels:
            continue
        if cost is not None and raw.get("cost") != cost:
            continue
        if not (raw.get("name") or "").startswith("Timewarped"):
            continue
        if "[DNT]" in (raw.get("name") or ""):
            continue
        if not _normal_card_id(card_id):
            continue
        if ensure_bg_card_registered(game, card_id) is not None:
            ids.append(card_id)
    return ids


class DiscoverTimewarpCard(Action):
    """Discover a card from a specific Timewarp pool and add it to hand."""

    def __init__(
        self,
        player,
        warp: str,
        cost: int,
        cardtypes: Iterable[CardType] = (CardType.MINION,),
        lock_turns: int = 0,
        followup: Optional[Action] = None,
    ):
        super().__init__()
        self.player = player
        self.warp = warp
        self.cost = cost
        self.cardtypes = tuple(cardtypes)
        self.lock_turns = lock_turns
        self.followup = followup

    def do(self, source, game, target=None) -> None:
        if len(self.player.hand) >= MAX_HAND_SIZE:
            return
        candidates = timewarp_card_ids(game, self.warp, self.cost, self.cardtypes)
        if not candidates:
            return
        pool = game.rng.sample(candidates, min(3, len(candidates)))
        options = [(cid, game.card_db.get(cid).name) for cid in pool]

        def _on_choice(index):
            chosen_id = pool[index]
            card = create_generated_entity(game, chosen_id, self.player, Zone.HAND)
            if card is None:
                return None
            if self.lock_turns > 0:
                card.set_tag(GameTag.LOCKED_IN_HAND_TURNS, self.lock_turns)
            if not game.add_to_hand(self.player, card):
                return None
            game.broadcast("DISCOVER", self.player, chosen_id)
            return self.followup

        game._pending_choice = PendingChoice(
            "timewarp", options, source, self.player, _on_choice,
        )


class TransformHandCardIntoTimewarp(Action):
    """Transform a hand card into a random Timewarp card."""

    def __init__(
        self,
        card,
        warp: str,
        cost: int,
        cardtypes: Iterable[CardType] = (CardType.MINION, CardType.SPELL),
    ):
        super().__init__()
        self.card = card
        self.warp = warp
        self.cost = cost
        self.cardtypes = tuple(cardtypes)

    def do(self, source, game, target=None) -> None:
        player = self.card.controller
        if player is None or self.card not in player.hand:
            return
        candidates = timewarp_card_ids(game, self.warp, self.cost, self.cardtypes)
        if not candidates:
            return
        chosen_id = game.rng.choice(candidates)
        new_card = create_generated_entity(game, chosen_id, player, Zone.HAND)
        if new_card is None:
            return
        idx = player.hand.index(self.card)
        player.hand[idx] = new_card
        self.card.zone = Zone.REMOVED
        game.broadcast("HAND_CARD_TRANSFORMED", player, self.card, new_card)


class GainNextTimewarpChronum(Action):
    """Track Chronum that should be granted at the next Timewarp."""

    def __init__(self, player, amount: int):
        super().__init__()
        self.player = player
        self.amount = amount

    def do(self, source, game, target=None) -> None:
        current = self.player.get_tag(GameTag.NEXT_TIMEWARP_CHRONUM_BONUS, 0)
        self.player.set_tag(GameTag.NEXT_TIMEWARP_CHRONUM_BONUS, current + self.amount)


class SaveChronumForNextTimewarp(Action):
    """Carry unspent Chronum forward to the next Timewarp."""

    def __init__(self, player):
        super().__init__()
        self.player = player

    def do(self, source, game, target=None) -> None:
        chronum = self.player.get_tag(GameTag.CHRONUM, 0)
        saved = self.player.get_tag(GameTag.SAVED_CHRONUM, 0)
        self.player.set_tag(GameTag.SAVED_CHRONUM, saved + chronum)
        self.player.set_tag(GameTag.CHRONUM, 0)


_KEYWORD_TAGS = (
    GameTag.TAUNT,
    GameTag.DIVINE_SHIELD,
    GameTag.POISONOUS,
    GameTag.VENOMOUS,
    GameTag.REBORN,
    GameTag.WINDFURY,
    GameTag.CLEAVE,
    GameTag.MAGNETIC,
)


def _previous_entry_card_id(entry):
    if isinstance(entry, dict):
        return entry.get("card_id") or entry.get("id")
    return entry.get_tag(GameTag.CARD_ID, None)


def _previous_entry_stats(entry):
    if isinstance(entry, dict):
        return entry.get("atk"), entry.get("health")
    return entry.atk, entry.max_health


def _apply_previous_entry_state(minion, entry, preserve_stats: bool, fixed_stats=None):
    if fixed_stats is not None:
        minion.set_tag(GameTag.BASE_ATK, fixed_stats[0])
        minion.set_tag(GameTag.BASE_HEALTH, fixed_stats[1])
        minion.set_tag(GameTag.HEALTH, fixed_stats[1])
    elif preserve_stats:
        atk, health = _previous_entry_stats(entry)
        if atk is not None and health is not None:
            minion.set_tag(GameTag.BASE_ATK, atk)
            minion.set_tag(GameTag.BASE_HEALTH, health)
            minion.set_tag(GameTag.HEALTH, health)

    if isinstance(entry, dict):
        keywords = set(entry.get("keywords", ()))
        for tag in _KEYWORD_TAGS:
            if entry.get(tag.name) or entry.get(str(tag)) or tag.name in keywords:
                minion.set_tag(tag, True)
    else:
        for tag in _KEYWORD_TAGS:
            if entry.get_tag(tag, False):
                minion.set_tag(tag, True)


class DiscoverPreviousWarbandMinion(Action):
    """Discover from player.previous_game_warband when the caller provides it."""

    def __init__(self, player, preserve_stats: bool = True, fixed_stats=None):
        super().__init__()
        self.player = player
        self.preserve_stats = preserve_stats
        self.fixed_stats = fixed_stats

    def do(self, source, game, target=None) -> None:
        if len(self.player.hand) >= MAX_HAND_SIZE:
            return
        entries = [
            entry for entry in getattr(self.player, "previous_game_warband", [])
            if _previous_entry_card_id(entry)
        ]
        if not entries:
            return
        pool = game.rng.sample(entries, min(3, len(entries)))
        options = []
        for entry in pool:
            card_id = _previous_entry_card_id(entry)
            ensure_bg_card_registered(game, card_id)
            data = game.card_db.get(card_id)
            options.append((card_id, data.name if data else card_id))

        def _on_choice(index):
            entry = pool[index]
            card_id = _previous_entry_card_id(entry)
            minion = create_generated_entity(game, card_id, self.player, Zone.HAND)
            if minion is None:
                minion = game.create_minion(card_id)
                if minion is None:
                    return None
                minion.controller = self.player
                minion.zone = Zone.HAND
            _apply_previous_entry_state(
                minion,
                entry,
                preserve_stats=self.preserve_stats,
                fixed_stats=self.fixed_stats,
            )
            if not game.add_to_hand(self.player, minion):
                return None
            game.broadcast("DISCOVER", self.player, card_id)
            return None

        game._pending_choice = PendingChoice(
            "previous_warband", options, source, self.player, _on_choice,
        )
