"""Strategic recruit policy for simulator self-play and benchmarks.

This is a deterministic heuristic policy, not a trained neural model.  It is
intended to be the stronger baseline that future self-play training imitates or
beats: score cards by stats, economy, tribe fit, mechanics, discover choices,
and board position instead of only buying the largest immediate body.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from hsrl.agents.combo_packages import (
    combo_breakdown_for_entity,
    combo_score_for_card_data,
    combo_score_for_entity,
    combo_state_trace,
)
from hsrl.core.actions import MAX_HAND_SIZE
from hsrl.core.enums import CardType, GameTag, Race


TRIBE_RACES = {
    Race.BEAST,
    Race.DEMON,
    Race.DRAGON,
    Race.ELEMENTAL,
    Race.MECH,
    Race.MURLOC,
    Race.NAGA,
    Race.PIRATE,
    Race.QUILBOAR,
    Race.UNDEAD,
}

KEYWORD_WEIGHTS = {
    GameTag.DIVINE_SHIELD: 5.0,
    GameTag.VENOMOUS: 7.0,
    GameTag.POISONOUS: 7.0,
    GameTag.REBORN: 4.0,
    GameTag.WINDFURY: 3.0,
    GameTag.MEGA_WINDFURY: 6.0,
    GameTag.CLEAVE: 6.0,
    GameTag.TAUNT: 1.5,
    GameTag.DEATHRATTLE: 2.5,
    GameTag.BATTLECRY: 2.0,
    GameTag.Avenge: 3.5,
    GameTag.SPELLCRAFT: 3.0,
    GameTag.RALLY: 2.5,
    GameTag.FODDER: 2.0,
    GameTag.CHROMADRAKE: 2.0,
    GameTag.END_OF_TURN: 5.0,
    GameTag.START_OF_COMBAT: 4.0,
    GameTag.START_OF_TURN: 4.0,
    GameTag.ON_SELL: 3.0,
    GameTag.MAGNETIC: 3.0,
}

ECONOMY_TERMS = (
    "gold",
    "coin",
    "refresh",
    "costs",
    "cost",
    "sell",
    "buy",
)

SCALING_TERMS = (
    "wherever",
    "each turn",
    "end of your turn",
    "start of your turn",
    "after you",
    "whenever",
    "improve",
    "triples",
    "for the rest",
)

DISCOVER_TERMS = (
    "discover",
    "get a",
    "get an",
    "add a",
)

DEFAULT_POLICY_WEIGHTS = {
    "stats": 1.0,
    "tier": 1.0,
    "keywords": 1.0,
    "tribe": 1.0,
    "combo": 1.0,
    "duplicate": 1.0,
    "text": 1.0,
    "spell": 1.0,
    "trinket": 1.0,
    "buy_cost": 1.0,
    "leveling": 1.0,
}


@dataclass(frozen=True)
class Candidate:
    kind: str
    entity: Any
    score: float
    replacement: Any | None = None
    breakdown: dict[str, float] | None = None


@dataclass
class RecruitTurnTimer:
    turn: int
    budget_seconds: float
    max_actions: int | None = None
    used_seconds: float = 0.0
    exhausted: bool = False
    actions: Counter[str] = field(default_factory=Counter)
    denied_actions: Counter[str] = field(default_factory=Counter)

    @property
    def action_count(self) -> int:
        return sum(self.actions.values())

    def spend(self, action: str, seconds: float) -> bool:
        seconds = max(0.0, float(seconds))
        if self.max_actions is not None and self.action_count >= self.max_actions:
            self.exhausted = True
            self.denied_actions[action] += 1
            return False
        if self.used_seconds + seconds > self.budget_seconds:
            self.exhausted = True
            self.denied_actions[action] += 1
            return False
        self.used_seconds += seconds
        self.actions[action] += 1
        return True

    def to_summary(self) -> dict[str, Any]:
        return {
            "turn": self.turn,
            "budget_seconds": round(self.budget_seconds, 2),
            "used_seconds": round(self.used_seconds, 2),
            "action_count": self.action_count,
            "max_actions": self.max_actions,
            "exhausted": self.exhausted,
            "actions": dict(self.actions),
            "denied_actions": dict(self.denied_actions),
        }


class StrategicRecruitPolicy:
    """Card-aware recruit policy used by ``Game.run_full_game``.

    The policy is intentionally transparent.  Every decision is based on a
    score that can later become a feature for self-play or policy distillation.
    """

    max_actions_per_turn = 80
    max_free_hand_plays_per_turn = 40
    turn_timer_enabled = True
    turn_timer_base_seconds = 55.0
    turn_timer_seconds_per_turn = 3.0
    turn_timer_max_seconds = 115.0
    turn_timer_max_actions = 45
    turn_timer_action_seconds = {
        "buy_minion": 1.2,
        "buy_spell": 0.8,
        "buy_trinket": 3.0,
        "discover": 2.5,
        "hero_power": 1.0,
        "play_minion": 1.1,
        "play_spell": 1.15,
        "refresh": 0.85,
        "sell_minion": 0.75,
        "upgrade": 0.9,
    }

    def __init__(self, weights: dict[str, float] | None = None):
        self.weights = dict(DEFAULT_POLICY_WEIGHTS)
        if weights:
            for key, value in weights.items():
                if key in self.weights:
                    self.weights[key] = float(value)

    def to_dict(self) -> dict[str, float]:
        return dict(self.weights)

    @classmethod
    def from_dict(cls, weights: dict[str, float]) -> "StrategicRecruitPolicy":
        return cls(weights=weights)

    def _w(self, name: str) -> float:
        return float(self.weights.get(name, DEFAULT_POLICY_WEIGHTS[name]))

    def play_turn(self, game: Any, player: Any) -> None:
        timer = getattr(game, "_active_recruit_turn_timer", None)
        owns_timer = timer is None
        if owns_timer:
            timer = self._start_turn_timer(game)
        previous_timer = getattr(game, "_active_recruit_turn_timer", None)
        previous_timer_policy = getattr(game, "_active_recruit_turn_policy", None)
        previous_timer_player = getattr(game, "_active_recruit_turn_player", None)
        if owns_timer:
            game._active_recruit_turn_timer = timer
            game._active_recruit_turn_policy = self
            game._active_recruit_turn_player = player
        else:
            game._active_recruit_turn_policy = self
        actions = 0
        try:
            self._resolve_waiting_choices(game, player, timer)
            self._buy_best_trinket(game, player, timer)

            while player.gold > 0 and actions < self.max_actions_per_turn and not timer.exhausted:
                actions += 1
                self._resolve_waiting_choices(game, player, timer)
                self._position_board(game, player)
                self._play_free_hand_cards(game, player, timer)
                self._resolve_waiting_choices(game, player, timer)
                self._buy_best_trinket(game, player, timer)
                if timer.exhausted:
                    break

                if self._maybe_get_buddy(game, player, timer):
                    continue

                if self._maybe_use_hero_power(game, player, timer):
                    continue

                best = self._best_purchase_candidate(game, player)
                if self._should_upgrade_now(player, best):
                    if not self._spend_turn_time(timer, "upgrade"):
                        break
                    self._record_decision(
                        game,
                        player,
                        "upgrade",
                        {"target_tier": player.tavern_tier + 1, "cost": self._upgrade_cost(player)},
                        alternatives=self._candidate_alternatives(player),
                        reason="curve_target",
                    )
                    self._upgrade(game, player, timer)
                    continue

                if best is not None and self._is_worth_buying(player, best):
                    if not self._spend_turn_actions(timer, self._candidate_turn_actions(best, player)):
                        break
                    self._record_decision(
                        game,
                        player,
                        "purchase",
                        self._candidate_to_trace(best, player),
                        alternatives=self._candidate_alternatives(player),
                        reason="best_affordable_candidate",
                    )
                    self._execute_candidate(game, player, best, timer)
                    continue

                if self._should_upgrade_late(player):
                    if not self._spend_turn_time(timer, "upgrade"):
                        break
                    self._record_decision(
                        game,
                        player,
                        "upgrade",
                        {"target_tier": player.tavern_tier + 1, "cost": self._upgrade_cost(player)},
                        alternatives=self._candidate_alternatives(player),
                        reason="late_gold_sink",
                    )
                    self._upgrade(game, player, timer)
                    continue

                if self._should_refresh(game, player):
                    if not self._spend_turn_time(timer, "refresh"):
                        break
                    self._record_decision(
                        game,
                        player,
                        "refresh",
                        {"cost": 0 if player.get_tag(GameTag.FREE_REFRESH_REMAINING, 0) > 0 else 1},
                        alternatives=self._candidate_alternatives(player),
                        reason="search_better_shop",
                    )
                    self._refresh(game, player, timer)
                    continue

                self._record_decision(
                    game,
                    player,
                    "end_turn",
                    {"gold_left": player.gold},
                    alternatives=self._candidate_alternatives(player),
                    reason="no_profitable_action",
                )
                break

            if not timer.exhausted:
                self._play_free_hand_cards(game, player, timer)
            self._position_board(game, player)
            self._resolve_waiting_choices(game, player, timer)
        finally:
            if owns_timer:
                self._commit_turn_timer(player, timer)
                game._active_recruit_turn_timer = previous_timer
                game._active_recruit_turn_policy = previous_timer_policy
                game._active_recruit_turn_player = previous_timer_player
            else:
                game._active_recruit_turn_policy = previous_timer_policy

    # ------------------------------------------------------------------
    # Public scoring helpers.  Tests and future teacher/search code can use
    # these directly without running a full turn.

    def score_entity(self, entity: Any, player: Any) -> float:
        card_type = entity.get_tag(GameTag.CARDTYPE, CardType.INVALID)
        if card_type == CardType.MINION:
            return self.score_minion(entity, player)
        if card_type == CardType.SPELL:
            return self.score_spell(entity, player)
        if card_type == CardType.TRINKET:
            return self.score_trinket_card(entity.get_tag(GameTag.CARD_ID, ""), player.game, player)
        return self._text_score(entity) + self._tier_score(entity)

    def score_minion(self, minion: Any, player: Any) -> float:
        return sum(self._score_minion_breakdown(minion, player).values())

    def _score_minion_breakdown(self, minion: Any, player: Any) -> dict[str, float]:
        atk = int(getattr(minion, "atk", minion.get_tag(GameTag.ATK, 0)) or 0)
        health = int(getattr(minion, "health", minion.get_tag(GameTag.HEALTH, 0)) or 0)
        aura_atk, aura_health = player.get_global_aura_bonus(minion)
        tier = int(getattr(minion, "tech_level", minion.get_tag(GameTag.TECH_LEVEL, 1)) or 1)

        parts = {
            "stats": ((atk + aura_atk) * 1.05 + (health + aura_health) * 0.95) * self._w("stats"),
            "tier": tier * 1.4 * self._w("tier"),
            "keywords": self._keyword_score(minion) * self._w("keywords"),
            "tribe": self._tribe_synergy_score(minion, player) * self._w("tribe"),
            "duplicate": self._duplicate_score(minion, player) * self._w("duplicate"),
            "text": self._text_score(minion) * self._w("text"),
        }
        combo = combo_score_for_entity(minion, player)
        if combo:
            parts["combo"] = combo * self._w("combo")
        if minion.get_tag(GameTag.GOLDEN, False):
            parts["golden"] = 7.0
        if minion.get_tag(GameTag.LOCKED_IN_HAND_TURNS, 0):
            parts["locked"] = -3.0
        return parts

    def score_spell(self, spell: Any, player: Any) -> float:
        return sum(self._score_spell_breakdown(spell, player).values())

    def _score_spell_breakdown(self, spell: Any, player: Any) -> dict[str, float]:
        cost = int(spell.get_tag(GameTag.COST, 0) or 0)
        text = self._entity_text(spell)
        name = str(spell.get_tag(GameTag.NAME, "") or "").lower()
        board_size = len(player.get_board_minions())
        parts = {"base": 1.0, "cost": -cost * 0.45}

        if any(term in text for term in ("give", "+", "stats", "attack", "health")):
            parts["buff"] = min(board_size, 7) * 1.6
        if "tavern" in text and any(term in text for term in ("give", "has", "stats", "+")):
            parts["shop_buff"] = 4.0
        if any(term in text for term in ECONOMY_TERMS):
            parts["economy"] = 4.0
        if any(term in text for term in DISCOVER_TERMS):
            parts["discover"] = 5.0
        if "gold" in name:
            parts["gold_name"] = 3.0
        if "refresh" in name:
            parts["refresh_name"] = 2.0
        if "blood gem" in text:
            parts["quilboar"] = self._race_count(player, Race.QUILBOAR) * 1.5
        if "spellcraft" in text or "naga" in text:
            parts["naga"] = self._race_count(player, Race.NAGA) * 1.2
        if "magnetic" in text:
            parts["mech"] = self._race_count(player, Race.MECH) * 1.8
        if "deathrattle" in text:
            parts["deathrattle"] = self._mechanic_count(player, GameTag.DEATHRATTLE) * 1.0

        parts["text"] = self._text_score(spell) * self._w("text")
        combo = combo_score_for_entity(spell, player)
        if combo:
            parts["combo"] = combo * self._w("combo")
        spell_weight = self._w("spell")
        if spell_weight != 1.0:
            return {key: value * spell_weight for key, value in parts.items()}
        return parts

    def score_trinket_card(self, card_id: str, game: Any, player: Any) -> float:
        return sum(self._score_trinket_breakdown(card_id, game, player).values())

    def _score_trinket_breakdown(self, card_id: str, game: Any, player: Any) -> dict[str, float]:
        data = game.card_db.get(card_id) if game and game.card_db else None
        if data is None:
            return {"missing": -100.0}
        cost = int(data.tags.get(GameTag.COST, 3) if data.tags else 3)
        text = self._card_data_text(data)
        dominant = self._dominant_tribe(player)

        parts = {"base": 8.0, "cost": -cost * 1.25}
        if player.gold < cost:
            parts["unaffordable"] = -20.0
        if dominant and dominant.name.lower() in text:
            parts["dominant_tribe"] = 12.0
        if any(r.name.lower() in text for r in TRIBE_RACES if r != dominant):
            parts["off_tribe"] = -2.0
        if any(term in text for term in SCALING_TERMS):
            parts["scaling"] = 8.0
        if any(term in text for term in ECONOMY_TERMS):
            parts["economy"] = 5.0
        if any(term in text for term in DISCOVER_TERMS):
            parts["discover"] = 4.0
        if "greater" in text or "tier 7" in text:
            parts["premium"] = 2.0
        combo = combo_score_for_card_data(data, player)
        if combo:
            parts["combo"] = combo * self._w("combo")
        trinket_weight = self._w("trinket")
        if trinket_weight != 1.0:
            return {key: value * trinket_weight for key, value in parts.items()}
        return parts

    def score_discover_option(self, game: Any, player: Any, option: tuple[Any, Any], choice_type: str = "") -> float:
        card_id = str(option[0])
        name = str(option[1] if len(option) > 1 else card_id)
        data = game.card_db.get(card_id) if game and game.card_db else None
        if data is None:
            return self._text_phrase_score(name)

        if data.cardtype == CardType.MINION:
            try:
                entity = game.card_db.create_minion(card_id, game=None)
            except KeyError:
                return self._text_phrase_score(name)
            entity.controller = player
            return self.score_minion(entity, player)
        if data.cardtype == CardType.SPELL:
            try:
                entity = game.card_db.create_spell(card_id, game=None)
            except KeyError:
                return self._card_data_score(data, player)
            entity.controller = player
            return self.score_spell(entity, player)
        if data.cardtype == CardType.TRINKET:
            return self.score_trinket_card(card_id, game, player)
        if data.cardtype == CardType.HERO_POWER:
            return self._card_data_score(data, player) + 4.0
        if "prize" in choice_type:
            return self._card_data_score(data, player) + 2.0
        return self._card_data_score(data, player)

    # ------------------------------------------------------------------
    # Turn execution.

    def _purchase_candidates(self, game: Any, player: Any) -> list[Candidate]:
        board = player.get_board_minions()
        board_score = self._board_score(player)
        candidates: list[Candidate] = []

        for entity in list(player.tavern):
            candidate = self._score_purchase_entity(game, player, entity, board, board_score)
            if candidate is not None:
                candidates.append(candidate)
        candidates.sort(key=lambda candidate: candidate.score, reverse=True)
        self._last_purchase_candidates = candidates
        return candidates

    def _score_purchase_entity(
        self,
        game: Any,
        player: Any,
        entity: Any,
        board: list[Any],
        board_score: float,
    ) -> Candidate | None:
        if entity.dead:
            return None
        card_type = entity.get_tag(GameTag.CARDTYPE, CardType.INVALID)
        if card_type not in (CardType.MINION, CardType.SPELL):
            return None
        cost = int(entity.get_tag(GameTag.COST, 3 if card_type == CardType.MINION else 0) or 0)
        if cost > player.gold or len(player.hand) >= MAX_HAND_SIZE:
            return None

        if card_type == CardType.SPELL:
            parts = self._score_spell_breakdown(entity, player)
            parts["board_context"] = board_score * 0.05
            parts["buy_cost"] = -cost * self._w("buy_cost")
            return Candidate("spell", entity, sum(parts.values()), breakdown=parts)
        if len(board) < 7:
            parts = self._score_minion_breakdown(entity, player)
            parts["buy_cost"] = -cost * 1.2 * self._w("buy_cost")
            return Candidate("minion", entity, sum(parts.values()), breakdown=parts)

        weakest = min(board, key=lambda m: self.score_minion(m, player))
        replacement_gain = self.score_minion(entity, player) - self.score_minion(weakest, player)
        parts = {
            "replacement_gain": replacement_gain,
            "buy_cost": -cost * 0.6 * self._w("buy_cost"),
            "board_space": 1.0,
        }
        return Candidate("replace_minion", entity, sum(parts.values()), weakest, parts)

    def _best_purchase_candidate(self, game: Any, player: Any) -> Candidate | None:
        candidates = self._purchase_candidates(game, player)
        return candidates[0] if candidates else None

    def _start_turn_timer(self, game: Any) -> RecruitTurnTimer:
        turn = max(1, int(getattr(game, "turn", 1) or 1))
        if not self.turn_timer_enabled:
            return RecruitTurnTimer(turn=turn, budget_seconds=10**9, max_actions=None)
        budget = min(
            self.turn_timer_max_seconds,
            self.turn_timer_base_seconds + max(0, turn - 1) * self.turn_timer_seconds_per_turn,
        )
        return RecruitTurnTimer(turn=turn, budget_seconds=budget, max_actions=self.turn_timer_max_actions)

    def _commit_turn_timer(self, player: Any, timer: RecruitTurnTimer) -> None:
        if not self.turn_timer_enabled:
            return
        summary = timer.to_summary()
        summaries = list(getattr(player, "_recruit_timer_summaries", []) or [])
        summaries.append(summary)
        player._recruit_timer_summaries = summaries
        player._last_recruit_timer_summary = summary

    def _turn_action_seconds(self, action: str) -> float:
        return float(self.turn_timer_action_seconds.get(action, 1.0))

    def _spend_turn_time(self, timer: RecruitTurnTimer, action: str) -> bool:
        return timer.spend(action, self._turn_action_seconds(action))

    def _spend_turn_actions(self, timer: RecruitTurnTimer, actions: list[str]) -> bool:
        if timer.max_actions is not None and timer.action_count + len(actions) > timer.max_actions:
            denied_index = max(0, timer.max_actions - timer.action_count)
            denied_action = actions[denied_index] if denied_index < len(actions) else actions[-1]
            timer.exhausted = True
            timer.denied_actions[denied_action] += 1
            return False
        projected = timer.used_seconds
        for action in actions:
            projected += self._turn_action_seconds(action)
            if projected > timer.budget_seconds:
                timer.exhausted = True
                timer.denied_actions[action] += 1
                return False
        for action in actions:
            timer.spend(action, self._turn_action_seconds(action))
        return True

    def _candidate_turn_actions(self, candidate: Candidate, player: Any) -> list[str]:
        if candidate.kind == "spell":
            return ["buy_spell"]
        if candidate.kind == "replace_minion":
            return ["sell_minion", "buy_minion", "play_minion"]
        actions = ["buy_minion"]
        if len(player.get_board_minions()) < 7:
            actions.append("play_minion")
        return actions

    def _execute_candidate(self, game: Any, player: Any, candidate: Candidate, timer: RecruitTurnTimer) -> None:
        if candidate.kind == "replace_minion" and candidate.replacement is not None:
            game.sell_minion(player, candidate.replacement)
            self._resolve_waiting_choices(game, player, timer)

        if candidate.kind == "spell":
            game.buy_spell(player, candidate.entity)
            self._resolve_waiting_choices(game, player, timer)
            if candidate.entity in player.hand:
                game.play_spell(player, candidate.entity)
            self._resolve_waiting_choices(game, player, timer)
            return

        game.buy_minion(player, candidate.entity)
        self._resolve_waiting_choices(game, player, timer)
        if candidate.entity in player.hand and len(player.get_board_minions()) < 7:
            position = self._best_insert_position(player, candidate.entity)
            game.play_minion(player, candidate.entity, position=position)
        self._resolve_waiting_choices(game, player, timer)
        self._position_board(game, player)

    def _play_free_hand_cards(self, game: Any, player: Any, timer: RecruitTurnTimer) -> None:
        played = True
        plays = 0
        while played and plays < self.max_free_hand_plays_per_turn and not timer.exhausted:
            played = False
            for card in list(player.hand):
                if card.get_tag(GameTag.LOCKED_IN_HAND_TURNS, 0) > 0:
                    continue
                card_type = card.get_tag(GameTag.CARDTYPE, CardType.INVALID)
                if card_type == CardType.MINION and len(player.get_board_minions()) < 7:
                    if not self._spend_turn_time(timer, "play_minion"):
                        return
                    position = self._best_insert_position(player, card)
                    game.play_minion(player, card, position=position)
                    self._resolve_waiting_choices(game, player, timer)
                    plays += 1
                    played = True
                    break
                if card_type == CardType.SPELL and self.score_spell(card, player) >= 0.5:
                    game.play_spell(player, card)
                    if card in player.hand:
                        return
                    self._resolve_waiting_choices(game, player, timer)
                    plays += 1
                    played = True
                    break

    def _buy_best_trinket(self, game: Any, player: Any, timer: RecruitTurnTimer) -> bool:
        offers = list(getattr(player, "_pending_trinket_offers", []) or [])
        if not offers:
            return False
        affordable = [
            (i, self.score_trinket_card(card_id, game, player))
            for i, card_id in enumerate(offers)
            if player.gold >= game._get_trinket_cost(card_id)
        ]
        if not affordable:
            return False
        best_index, best_score = max(affordable, key=lambda item: item[1])
        if best_score < -5.0:
            return False
        if not self._spend_turn_time(timer, "buy_trinket"):
            return False
        self._record_decision(
            game,
            player,
            "buy_trinket",
            self._trinket_to_trace(offers[best_index], best_index, best_score, game, player),
            alternatives=[
                self._trinket_to_trace(offers[index], index, score, game, player)
                for index, score in sorted(affordable, key=lambda item: item[1], reverse=True)
            ],
            reason="best_affordable_trinket",
        )
        bought = game.buy_trinket(player, best_index)
        if bought:
            game.resolve_queue()
            self._resolve_waiting_choices(game, player, timer)
        return bought

    def _maybe_get_buddy(self, game: Any, player: Any, timer: RecruitTurnTimer) -> bool:
        if not getattr(player, "_buddy_card_id", None):
            return False
        if player._buddy_obtained:
            return False
        if player._buddy_meter < player._buddy_meter_max or player.gold < player._buddy_cost:
            return False
        if not self._spend_turn_time(timer, "buy_minion"):
            return False
        buddy = game.get_buddy(player)
        if buddy is None:
            return False
        self._resolve_waiting_choices(game, player, timer)
        return True

    def _maybe_use_hero_power(self, game: Any, player: Any, timer: RecruitTurnTimer) -> bool:
        if player.get_tag(GameTag.HERO_POWER_USED, False) and player.get_tag(GameTag.HERO_POWER_EXTRA_USES, 0) <= 0:
            return False
        cost = int(player.hero_power_cost or 0)
        if cost > player.gold:
            return False
        if player.gold - cost < 0:
            return False
        if cost <= 1 or player.gold >= cost + 3 or self._board_score(player) < 20:
            if not self._spend_turn_time(timer, "hero_power"):
                return False
            self._record_decision(
                game,
                player,
                "hero_power",
                {"cost": cost},
                alternatives=self._candidate_alternatives(player),
                reason="affordable_hero_power",
            )
            game.use_hero_power(player)
            self._resolve_waiting_choices(game, player, timer)
            return True
        return False

    def _upgrade(self, game: Any, player: Any, timer: RecruitTurnTimer) -> None:
        from hsrl.core.actions import UpgradeTavern

        game.queue_action(UpgradeTavern(player))
        game.resolve_queue()
        self._resolve_waiting_choices(game, player, timer)

    def _refresh(self, game: Any, player: Any, timer: RecruitTurnTimer) -> None:
        from hsrl.core.actions import SpendGold

        free = player.get_tag(GameTag.FREE_REFRESH_REMAINING, 0)
        game.refresh_tavern(player)
        if free <= 0:
            game.queue_action(SpendGold(player, 1))
            game.resolve_queue()
        self._resolve_waiting_choices(game, player, timer)

    def _resolve_waiting_choices(self, game: Any, player: Any, timer: RecruitTurnTimer) -> None:
        while getattr(game, "_pending_targeted_queue", []):
            game.auto_resolve_pending_target()
            game.resolve_queue()
        guard = 0
        while getattr(game, "_pending_choice", None) is not None and guard < 20:
            guard += 1
            choice = game._pending_choice
            if getattr(choice, "player", player) is not player:
                index = game.rng.randrange(len(choice.options))
            elif not self._spend_turn_time(timer, "discover"):
                index = 0
            else:
                scored = [
                    (i, self.score_discover_option(game, player, option, choice.choice_type))
                    for i, option in enumerate(choice.options)
                ]
                index = max(scored, key=lambda item: item[1])[0]
                self._record_decision(
                    game,
                    player,
                    "discover",
                    self._discover_to_trace(choice.options[index], index, scored[index][1]),
                    alternatives=[
                        self._discover_to_trace(choice.options[i], i, score)
                        for i, score in sorted(scored, key=lambda item: item[1], reverse=True)
                    ],
                    reason=str(choice.choice_type or "pending_choice"),
                )
            game.resolve_pending_choice(index)
            while getattr(game, "_pending_targeted_queue", []):
                game.auto_resolve_pending_target()
                game.resolve_queue()

    # ------------------------------------------------------------------
    # Economy.

    def _should_upgrade_now(self, player: Any, best: Candidate | None) -> bool:
        cost = self._upgrade_cost(player)
        if player.tavern_tier >= 6 or player.gold < cost:
            return False
        target = self._target_tier(player)
        if player.tavern_tier >= target:
            return False
        if len(player.get_board_minions()) <= 1 and player.health < 25:
            return False
        if best is not None and best.score >= self._buy_threshold(player) + 4.0:
            return False
        return True

    def _should_upgrade_late(self, player: Any) -> bool:
        cost = self._upgrade_cost(player)
        if player.tavern_tier >= 6 or player.gold < cost:
            return False
        if player.gold - cost >= 2 and player.health + player.armor >= 18:
            return True
        return player.gold == cost and player.tavern_tier < self._target_tier(player)

    def _should_refresh(self, game: Any, player: Any) -> bool:
        if player.gold < 1 and player.get_tag(GameTag.FREE_REFRESH_REMAINING, 0) <= 0:
            return False
        anomaly = game.active_anomaly
        if anomaly is not None and not isinstance(anomaly, bool) and getattr(anomaly, "_no_manual_refresh", False):
            return False
        if player.get_tag(GameTag.FREE_REFRESH_REMAINING, 0) > 0:
            return True
        if player.gold <= 1:
            return False
        if len(player.get_board_minions()) < 7 and player.gold >= 4:
            return True
        return player.gold >= 2 and self._board_score(player) < 45

    def _target_tier(self, player: Any) -> int:
        turn = int(getattr(player.game, "turn", 1) or 1)
        curve = {1: 1, 2: 1, 3: 2, 4: 2, 5: 3, 6: 3, 7: 4, 8: 4, 9: 5, 10: 5, 11: 6}
        target = curve.get(turn, 6)
        if self._w("leveling") >= 1.15 and turn >= 4:
            target = min(6, target + 1)
        elif self._w("leveling") <= 0.85:
            target = max(1, target - 1)
        if player.health + player.armor <= 12:
            target = max(1, target - 1)
        if self._board_score(player) > 65 and player.health + player.armor >= 22:
            target = min(6, target + 1)
        return target

    def _is_worth_buying(self, player: Any, candidate: Candidate) -> bool:
        return candidate.score >= self._buy_threshold(player)

    def _buy_threshold(self, player: Any) -> float:
        if len(player.get_board_minions()) < 3:
            return 2.0
        if player.tavern_tier <= 2:
            return 4.0
        return 6.0

    def _upgrade_cost(self, player: Any) -> int:
        return int(player.get_tag(GameTag.TAVERN_UPGRADE_COST, 5) or 5)

    # ------------------------------------------------------------------
    # Positioning.

    def _position_board(self, game: Any, player: Any) -> None:
        board = player.get_board_minions()
        if len(board) < 2:
            return
        ordered = sorted(board, key=lambda m: self._position_score(m, player), reverse=True)
        if ordered == board:
            return
        player.board[:] = ordered
        game._update_zone_positions(player.board)

    def _best_insert_position(self, player: Any, minion: Any) -> int:
        board = player.get_board_minions()
        if not board:
            return 0
        score = self._position_score(minion, player)
        for index, current in enumerate(board):
            if score > self._position_score(current, player):
                return index
        return len(board)

    def _position_score(self, minion: Any, player: Any) -> float:
        atk = int(getattr(minion, "atk", minion.get_tag(GameTag.ATK, 0)) or 0)
        score = atk
        if minion.has_tag(GameTag.CLEAVE):
            score += 20
        if minion.has_tag(GameTag.DIVINE_SHIELD):
            score += 9
        if minion.has_tag(GameTag.VENOMOUS) or minion.has_tag(GameTag.POISONOUS):
            score += 12
        if minion.has_tag(GameTag.WINDFURY) or minion.has_tag(GameTag.MEGA_WINDFURY):
            score += 7
        if minion.has_tag(GameTag.DEATHRATTLE) or minion.has_tag(GameTag.REBORN):
            score += 4
        if minion.has_tag(GameTag.START_OF_COMBAT) or minion.has_tag(GameTag.END_OF_TURN):
            score -= 2
        if self._entity_text(minion).find("your other") >= 0:
            score -= 4
        return score

    # ------------------------------------------------------------------
    # Scoring internals.

    def _board_score(self, player: Any) -> float:
        return sum(self.score_minion(m, player) for m in player.get_board_minions())

    def _keyword_score(self, entity: Any) -> float:
        total = 0.0
        for tag, weight in KEYWORD_WEIGHTS.items():
            if entity.has_tag(tag):
                total += weight
        return total

    def _tribe_synergy_score(self, entity: Any, player: Any) -> float:
        race = self._entity_race(entity)
        if race not in TRIBE_RACES and race != Race.ALL:
            return 0.0
        counts = self._tribe_counts(player)
        if race == Race.ALL:
            return 4.0 + max(counts.values(), default=0) * 0.8
        same = counts.get(race, 0)
        score = same * 2.3
        dominant = self._dominant_tribe(player)
        if dominant == race and same >= 2:
            score += 3.0
        if same == 0 and sum(counts.values()) >= 5:
            score -= 2.0
        text = self._entity_text(entity)
        if race.name.lower() in text:
            score += 1.5
        return score

    def _duplicate_score(self, entity: Any, player: Any) -> float:
        card_id = entity.get_tag(GameTag.CARD_ID, "")
        if not card_id:
            return 0.0
        copies = 0
        for zone in (player.board, player.hand):
            for other in zone:
                if other is not entity and other.get_tag(GameTag.CARD_ID, "") == card_id:
                    copies += 1
        if copies >= 2:
            return 12.0
        if copies == 1:
            return 4.0
        return 0.0

    def _text_score(self, entity: Any) -> float:
        return self._text_phrase_score(self._entity_text(entity))

    def _text_phrase_score(self, text: str) -> float:
        text = text.lower()
        score = 0.0
        score += sum(2.0 for term in ECONOMY_TERMS if term in text)
        score += sum(2.5 for term in SCALING_TERMS if term in text)
        score += sum(2.0 for term in DISCOVER_TERMS if term in text)
        for term in ("battlecry", "deathrattle", "avenge", "spellcraft", "magnetic", "blood gem"):
            if term in text:
                score += 2.0
        return score

    def _tier_score(self, entity: Any) -> float:
        return float(entity.get_tag(GameTag.TECH_LEVEL, 0) or 0) * 1.2

    def _card_data_score(self, data: Any, player: Any) -> float:
        score = float(getattr(data, "tech_level", 0) or 0) * 1.2
        score += self._text_phrase_score(self._card_data_text(data))
        race = getattr(data, "race", Race.NONE)
        if race in TRIBE_RACES:
            score += self._tribe_counts(player).get(race, 0) * 2.0
        score += combo_score_for_card_data(data, player) * self._w("combo")
        return score

    def _entity_text(self, entity: Any) -> str:
        name = str(entity.get_tag(GameTag.NAME, "") or "")
        text = str(entity.get_tag(GameTag.TEXT, "") or "")
        return f"{name} {text}".lower()

    def _card_data_text(self, data: Any) -> str:
        return f"{getattr(data, 'name', '')} {getattr(data, 'text', '')}".lower()

    def _entity_race(self, entity: Any) -> Race:
        race = getattr(entity, "race", None)
        if isinstance(race, Race):
            return race
        raw = entity.get_tag(GameTag.RACE, Race.NONE)
        try:
            return Race(raw)
        except ValueError:
            return Race.NONE

    def _tribe_counts(self, player: Any) -> Counter[Race]:
        counts: Counter[Race] = Counter()
        for minion in player.get_board_minions():
            race = self._entity_race(minion)
            if race in TRIBE_RACES:
                counts[race] += 1
            elif race == Race.ALL:
                for tribe in TRIBE_RACES:
                    counts[tribe] += 0.5
        return counts

    def _dominant_tribe(self, player: Any) -> Race | None:
        counts = self._tribe_counts(player)
        if not counts:
            return None
        race, count = counts.most_common(1)[0]
        return race if count > 0 else None

    def _race_count(self, player: Any, race: Race) -> float:
        return float(self._tribe_counts(player).get(race, 0))

    def _mechanic_count(self, player: Any, tag: GameTag) -> int:
        return sum(1 for minion in player.get_board_minions() if minion.has_tag(tag))

    # ------------------------------------------------------------------
    # Decision tracing.

    def _candidate_alternatives(self, player: Any, limit: int = 5) -> list[dict[str, Any]]:
        return [
            self._candidate_to_trace(candidate, player)
            for candidate in getattr(self, "_last_purchase_candidates", [])[:limit]
        ]

    def _record_decision(
        self,
        game: Any,
        player: Any,
        decision: str,
        chosen: dict[str, Any],
        *,
        alternatives: list[dict[str, Any]] | None = None,
        reason: str = "",
    ) -> None:
        if not getattr(game, "_policy_trace_enabled", False):
            return
        traces = getattr(game, "_policy_decision_traces", None)
        if traces is None:
            traces = []
            game._policy_decision_traces = traces
        limit = int(getattr(game, "_policy_trace_limit", 5000) or 0)
        if limit > 0 and len(traces) >= limit:
            game._policy_trace_truncated = int(getattr(game, "_policy_trace_truncated", 0) or 0) + 1
            return

        try:
            player_index = game.players.index(player)
        except ValueError:
            player_index = -1

        traces.append(
            {
                "schema_version": 1,
                "policy": type(self).__name__,
                "turn": int(getattr(game, "turn", 1) or 1),
                "player_index": player_index,
                "hero_id": player.get_tag(GameTag.CARD_ID, ""),
                "decision": decision,
                "reason": reason,
                "state": self._state_trace(player),
                "chosen": chosen,
                "alternatives": alternatives or [],
            }
        )

    def _state_trace(self, player: Any) -> dict[str, Any]:
        board = player.get_board_minions()
        return {
            "gold": int(player.gold),
            "health": int(player.health),
            "armor": int(player.armor),
            "tavern_tier": int(player.tavern_tier),
            "upgrade_cost": self._upgrade_cost(player),
            "board_size": len(board),
            "hand_size": len(player.hand),
            "shop_size": len(player.tavern),
            "board_score": round(self._board_score(player), 3),
            "dominant_tribe": (
                self._dominant_tribe(player).name.lower()
                if self._dominant_tribe(player) is not None
                else None
            ),
            "combo_intents": combo_state_trace(player),
            "board": [self._entity_summary(minion) for minion in board],
            "shop": [self._entity_summary(entity) for entity in player.tavern],
        }

    def _candidate_to_trace(self, candidate: Candidate, player: Any) -> dict[str, Any]:
        return {
            "kind": candidate.kind,
            "score": round(float(candidate.score), 4),
            "entity": self._entity_summary(candidate.entity),
            "replacement": (
                self._entity_summary(candidate.replacement)
                if candidate.replacement is not None
                else None
            ),
            "breakdown": {
                key: round(float(value), 4)
                for key, value in (candidate.breakdown or {}).items()
                if abs(float(value)) > 1e-9
            },
            "combo_roles": combo_breakdown_for_entity(candidate.entity, player)["packages"],
            "buy_threshold": round(self._buy_threshold(player), 4),
        }

    def _trinket_to_trace(
        self,
        card_id: str,
        index: int,
        score: float,
        game: Any,
        player: Any,
    ) -> dict[str, Any]:
        data = game.card_db.get(card_id) if game and game.card_db else None
        return {
            "index": index,
            "card_id": card_id,
            "name": getattr(data, "name", card_id) if data is not None else card_id,
            "cost": game._get_trinket_cost(card_id),
            "score": round(float(score), 4),
            "breakdown": {
                key: round(float(value), 4)
                for key, value in self._score_trinket_breakdown(card_id, game, player).items()
                if abs(float(value)) > 1e-9
            },
        }

    def _discover_to_trace(self, option: tuple[Any, Any], index: int, score: float) -> dict[str, Any]:
        return {
            "index": index,
            "card_id": str(option[0]),
            "name": str(option[1] if len(option) > 1 else option[0]),
            "score": round(float(score), 4),
        }

    def _entity_summary(self, entity: Any | None) -> dict[str, Any] | None:
        if entity is None:
            return None
        card_type = entity.get_tag(GameTag.CARDTYPE, CardType.INVALID)
        race = self._entity_race(entity)
        return {
            "card_id": entity.get_tag(GameTag.CARD_ID, ""),
            "name": entity.get_tag(GameTag.NAME, entity.get_tag(GameTag.CARD_ID, "")),
            "type": getattr(card_type, "name", str(card_type)).lower(),
            "tier": int(entity.get_tag(GameTag.TECH_LEVEL, getattr(entity, "tech_level", 0)) or 0),
            "cost": int(entity.get_tag(GameTag.COST, 0) or 0),
            "atk": int(getattr(entity, "atk", entity.get_tag(GameTag.ATK, 0)) or 0),
            "health": int(getattr(entity, "health", entity.get_tag(GameTag.HEALTH, 0)) or 0),
            "race": race.name.lower() if race not in (Race.INVALID, Race.NONE) else None,
            "keywords": [
                tag.name.lower()
                for tag in KEYWORD_WEIGHTS
                if entity.has_tag(tag)
            ],
        }
