"""Enhanced strategic policy with 1-step lookahead + triple setup + refresh logic.

Extends the StrategicRecruitPolicy scoring with three additions:

1. **1-step lookahead**: for each candidate buy, simulate "buy + play + re-score
   board" and add the delta to the score. This rewards cards that improve the
   board's *future* potential, not just immediate stats.

2. **Triple setup recognition**: if the player has 2 copies of a minion and
   the 3rd is available in the tavern, buy it even if a "better-stats" card
   is also available. The golden-minion payoff is ~3x a regular copy.

3. **Refresh heuristic**: when no candidate scores well (avg < threshold),
   refresh the tavern if gold allows. Stat-first policies never refresh
   and miss the "discover the right minion" play.

Pure heuristic — no NN checkpoints needed.
"""
from __future__ import annotations
from typing import Any

from hsrl.agents.strategic_policy import (
    Candidate,
    StrategicRecruitPolicy,
)
from hsrl.core.actions import MAX_HAND_SIZE
from hsrl.core.enums import CardType, GameTag


class SmartStrategicPolicy(StrategicRecruitPolicy):
    """Strategic policy + 1-step lookahead + triple setup + refresh."""

    # When lookahead boost > this, we treat it as a real value add
    lookahead_weight: float = 0.6
    # Minimum score for the best candidate before we consider refreshing
    refresh_threshold: float = -1.5
    # Bonus applied to a triple-setup candidate (3rd copy of a 2-of)
    triple_setup_bonus: float = 6.0

    def _evaluate_with_lookahead(
        self,
        candidate_entity: Any,
        game: Any,
        player: Any,
        baseline_board_score: float,
    ) -> float:
        """Score board gain from buying this card without mutating the game.

        Earlier versions used real buy/play calls and restored only player
        zones. That leaked game-level side effects such as event listeners,
        queues, counters, and RNG changes into the real simulation. Keep this
        estimate deliberately shallow and side-effect-free.
        """
        if candidate_entity.get_tag(GameTag.CARDTYPE, CardType.INVALID) != CardType.MINION:
            return 0.0
        board = player.get_board_minions()
        candidate_score = self.score_minion(candidate_entity, player)
        if len(board) < 7:
            after_score = baseline_board_score + candidate_score
        else:
            weakest = min(board, key=lambda m: self.score_minion(m, player))
            after_score = baseline_board_score - self.score_minion(weakest, player) + candidate_score
        return max(0.0, after_score - baseline_board_score) * self.lookahead_weight

    def _is_triple_setup(self, entity: Any, player: Any) -> bool:
        """True if buying this entity completes a triple (player has 2 copies
        of the same card on board or hand)."""
        if entity.get_tag(GameTag.CARDTYPE, CardType.INVALID) != CardType.MINION:
            return False
        card_id = entity.get_tag(GameTag.CARD_ID, "")
        if not card_id:
            return False
        copies = sum(
            1
            for other in list(player.board) + list(player.hand)
            if other is not entity and other.get_tag(GameTag.CARD_ID, "") == card_id
        )
        return copies >= 2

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
        if entity.get_tag(GameTag.CARDTYPE, CardType.INVALID) != CardType.MINION:
            return candidate

        parts = dict(candidate.breakdown or {})
        lookahead = self._evaluate_with_lookahead(entity, game, player, board_score)
        if lookahead:
            parts["lookahead"] = lookahead
        if self._is_triple_setup(entity, player):
            parts["triple_setup"] = self.triple_setup_bonus
        return Candidate(
            candidate.kind,
            candidate.entity,
            sum(parts.values()),
            candidate.replacement,
            parts,
        )

    def _should_refresh(self, game: Any, player: Any) -> bool:
        """Refresh when no candidate scored well. Override of base heuristic."""
        # Inherit the base heuristic first (gold, turn, free-refresh check)
        if not super()._should_refresh(game, player):
            return False
        # Only refresh if the current best candidate is weak
        best = self._best_purchase_candidate(game, player)
        if best is None:
            return True
        # If best scores below threshold, refresh is worth the gold
        return best.score < self.refresh_threshold
