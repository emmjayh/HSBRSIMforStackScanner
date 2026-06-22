"""Focused policy for probing the Undead Plaguerunner/Kel'Thuzad line."""

from __future__ import annotations

from typing import Any

from hsrl.agents.smart_strategic_policy import SmartStrategicPolicy
from hsrl.agents.strategic_policy import Candidate
from hsrl.core.enums import CardType, GameTag, Race


TACTIC_CARD_BONUSES = {
    "BG34_690": 38.0,        # Plaguerunner
    "BG28_308": 36.0,        # Archlich Kel'Thuzad
    "BG30_129": 34.0,        # Catacomb Crasher
    "BG34_Giant_342": 30.0,  # Timewarped Hag
    "BG35_334": 28.0,        # Skeletal Strafer
    "BG31_835": 26.0,        # Deathly Striker
    "BG25_008": 18.0,        # Eternal Knight
}

TACTIC_CARD_IDS = frozenset(TACTIC_CARD_BONUSES)
TACTIC_TEXT_TERMS = (
    "undead",
    "deathrattle",
    "reborn",
    "avenge",
    "summon",
    "doesn't fit",
    "full health and enchantments",
    "exact copy",
)


class UndeadFocusPolicy(SmartStrategicPolicy):
    """Smart policy with a strong bias toward one known high-scaling line.

    This is a probe policy, not a general ladder policy.  It deliberately
    overweights the cards and mechanics that make the Plaguerunner,
    Catacomb Crasher, Timewarped Hag, Deathly Striker, Eternal Knight, and
    Archlich Kel'Thuzad package work.
    """

    refresh_threshold = 8.0
    triple_setup_bonus = 9.0

    def _card_id(self, entity: Any) -> str:
        return str(entity.get_tag(GameTag.CARD_ID, "") or "")

    def _data_card_id(self, data: Any) -> str:
        return str(getattr(data, "id", "") or getattr(data, "card_id", "") or "")

    def _is_undead_entity(self, entity: Any) -> bool:
        return self._entity_race(entity) in (Race.UNDEAD, Race.ALL)

    def _is_undead_data(self, data: Any) -> bool:
        race = getattr(data, "race", Race.NONE)
        try:
            race = Race(race)
        except ValueError:
            race = Race.NONE
        return race in (Race.UNDEAD, Race.ALL)

    def _focus_text_bonus(self, text: str) -> float:
        text = text.lower()
        return sum(2.2 for term in TACTIC_TEXT_TERMS if term in text)

    def _focus_card_bonus(self, card_id: str) -> float:
        return TACTIC_CARD_BONUSES.get(card_id, 0.0)

    def _engine_piece_count(self, player: Any) -> int:
        count = 0
        for zone in (player.board, player.hand):
            for entity in zone:
                if self._card_id(entity) in TACTIC_CARD_IDS:
                    count += 1
        return count

    def _score_minion_breakdown(self, minion: Any, player: Any) -> dict[str, float]:
        parts = super()._score_minion_breakdown(minion, player)
        card_id = self._card_id(minion)
        focus = self._focus_card_bonus(card_id)
        if self._is_undead_entity(minion):
            focus += 9.0
            focus += min(self._engine_piece_count(player), 5) * 2.5
        elif player.tavern_tier >= 3 and self._engine_piece_count(player) >= 2:
            focus -= 10.0
        focus += self._focus_text_bonus(self._entity_text(minion))
        if minion.has_tag(GameTag.DEATHRATTLE):
            focus += 5.0
        if minion.has_tag(GameTag.REBORN):
            focus += 4.0
        if focus:
            parts["undead_focus"] = focus
        return parts

    def _score_spell_breakdown(self, spell: Any, player: Any) -> dict[str, float]:
        parts = super()._score_spell_breakdown(spell, player)
        text = self._entity_text(spell)
        focus = 0.0
        if "undead" in text or "deathrattle" in text or "reborn" in text:
            focus += 10.0
        if "discover" in text or "get a" in text or "summon" in text:
            focus += 4.0
        if "tavern" in text and ("spell" in text or "refresh" in text):
            focus += 1.5
        if focus:
            parts["undead_focus"] = focus
        return parts

    def _score_trinket_breakdown(self, card_id: str, game: Any, player: Any) -> dict[str, float]:
        parts = super()._score_trinket_breakdown(card_id, game, player)
        data = game.card_db.get(card_id) if game and game.card_db else None
        if data is None:
            return parts
        text = self._card_data_text(data)
        focus = self._focus_text_bonus(text)
        if "undead" in text or "deathrattle" in text or "reborn" in text:
            focus += 14.0
        if focus:
            parts["undead_focus"] = focus
        return parts

    def _card_data_score(self, data: Any, player: Any) -> float:
        score = super()._card_data_score(data, player)
        card_id = self._data_card_id(data)
        focus = self._focus_card_bonus(card_id)
        if self._is_undead_data(data):
            focus += 9.0 + min(self._engine_piece_count(player), 5) * 2.0
        focus += self._focus_text_bonus(self._card_data_text(data))
        return score + focus

    def _score_purchase_entity(
        self,
        game: Any,
        player: Any,
        entity: Any,
        board: list[Any],
        board_score: float,
    ) -> Candidate | None:
        candidate = super()._score_purchase_entity(game, player, entity, board, board_score)
        if candidate is None:
            return None
        parts = dict(candidate.breakdown or {})
        card_type = entity.get_tag(GameTag.CARDTYPE, CardType.INVALID)
        if card_type == CardType.MINION:
            card_id = self._card_id(entity)
            if card_id in TACTIC_CARD_IDS and len(board) >= 7:
                parts["force_engine_replacement"] = 16.0
            if not self._is_undead_entity(entity) and self._engine_piece_count(player) >= 3:
                parts["off_plan"] = -14.0
        return Candidate(
            candidate.kind,
            candidate.entity,
            sum(parts.values()),
            candidate.replacement,
            parts,
        )

    def _target_tier(self, player: Any) -> int:
        turn = int(getattr(player.game, "turn", 1) or 1)
        if turn >= 10:
            return 6
        if turn >= 8:
            return 5
        if turn >= 6:
            return 4
        if turn >= 4:
            return 3
        return super()._target_tier(player)

    def _buy_threshold(self, player: Any) -> float:
        if self._engine_piece_count(player) < 2:
            return super()._buy_threshold(player) - 1.5
        return super()._buy_threshold(player) + 1.0

    def _position_score(self, minion: Any, player: Any) -> float:
        order = {
            "BG34_690": 90.0,
            "BG30_129": 85.0,
            "BG35_334": 80.0,
            "BG34_Giant_342": 70.0,
            "BG25_008": 60.0,
            "BG31_835": 45.0,
            "BG28_308": -20.0,
        }
        card_id = self._card_id(minion)
        if card_id in order:
            return order[card_id] + min(float(getattr(minion, "atk", 0) or 0), 20.0) * 0.01
        score = super()._position_score(minion, player)
        if self._is_undead_entity(minion):
            score += 20.0
        return score
