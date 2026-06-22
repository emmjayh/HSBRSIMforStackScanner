"""Deterministic stress tests for core engine state invariants."""

import os
import random
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.anomalies  # noqa: F401 - register anomaly scripts
import hsrl.cards.heroes  # noqa: F401 - register hero scripts
import hsrl.cards.minions  # noqa: F401 - register minion scripts
import hsrl.cards.rewards  # noqa: F401 - register reward scripts
import hsrl.cards.spells  # noqa: F401 - register spell scripts
import hsrl.cards.trinkets  # noqa: F401 - register trinket scripts
from hsrl.core.actions import Destroy, TargetedAction
from hsrl.core.card_db import CARDS
from hsrl.core.enums import CardType, GameTag, Zone
from hsrl.core.game import Game
from hsrl.core.invariants import validate_game_integrity
from hsrl.core.minion_pool import MinionPool
from hsrl.core.player import Player


class TestEngineInvariantStress(unittest.TestCase):
    MINION_IDS = (
        "EXAMPLE_VANILLA",
        "EXAMPLE_TAUNT",
        "EXAMPLE_DEATHRATTLE",
    )

    def _game(self, seed):
        game = Game([], seed=seed)
        game.card_db = CARDS
        game.minion_pool = MinionPool(CARDS)
        p1 = Player(CARDS.get("EXAMPLE_VANILLA"), game=game)
        p2 = Player(CARDS.get("EXAMPLE_VANILLA"), game=game)
        p1.entity_id = 1
        p2.entity_id = 2
        p1.set_tag(GameTag.GOLD, 10)
        p2.set_tag(GameTag.GOLD, 10)
        game.players = [p1, p2]
        return game

    def _assert_integrity(self, game, seed, step, op_name):
        errors = validate_game_integrity(game)
        self.assertEqual(
            errors,
            [],
            f"seed={seed} step={step} op={op_name}: {errors}",
        )

    def _offer_minion(self, game, player, rng):
        if len(player.tavern) >= 7:
            return False
        minion = game.create_minion(rng.choice(self.MINION_IDS))
        minion.controller = player
        minion.zone = Zone.TAVERN
        minion.set_tag(GameTag.COST, 1)
        player.tavern.append(minion)
        return True

    def _offer_spell(self, game, player):
        if len(player.tavern) >= 7:
            return False
        spell = game.create_spell("EXAMPLE_TAVERN_SPELL")
        spell.controller = player
        spell.zone = Zone.TAVERN
        spell.set_tag(GameTag.COST, 1)
        player.tavern.append(spell)
        return True

    def _buy_random_tavern_card(self, game, player, rng):
        if not player.tavern:
            return False
        player.set_tag(GameTag.GOLD, 10)
        card = rng.choice(player.tavern)
        if card.get_tag(GameTag.CARDTYPE) == CardType.SPELL:
            game.buy_spell(player, card)
        else:
            game.buy_minion(player, card)
        return True

    def _play_random_minion(self, game, player, rng):
        candidates = [
            card for card in player.hand
            if card.get_tag(GameTag.CARDTYPE) == CardType.MINION
        ]
        if not candidates or len(player.board) >= 7:
            return False
        game.play_minion(player, rng.choice(candidates))
        return True

    def _play_random_spell(self, game, player, rng):
        candidates = [
            card for card in player.hand
            if card.get_tag(GameTag.CARDTYPE) == CardType.SPELL
        ]
        if not candidates:
            return False
        game.play_spell(player, rng.choice(candidates))
        return True

    def _sell_random_minion(self, game, player, rng):
        if not player.board:
            return False
        game.sell_minion(player, rng.choice(player.board))
        return True

    def _destroy_random_minion(self, game, rng):
        board = [minion for player in game.players for minion in player.board]
        if not board:
            return False
        game.queue_action(Destroy(rng.choice(board)))
        game.resolve_queue()
        return True

    def _drain_pending(self, game):
        while game.has_pending_target():
            game.auto_resolve_pending_target()
        if game._pending_choice is not None:
            game.resolve_pending_choice(0)

    def _summary(self, game):
        summary = []
        for player in game.players:
            summary.append(
                (
                    tuple(card.get_tag(GameTag.CARD_ID) for card in player.board),
                    tuple(card.get_tag(GameTag.CARD_ID) for card in player.hand),
                    tuple(card.get_tag(GameTag.CARD_ID) for card in player.tavern),
                    tuple(card.get_tag(GameTag.CARD_ID) for card in player.graveyard),
                    player.gold,
                    player.health,
                )
            )
        return tuple(summary)

    def _run_stress(self, seed, steps=120):
        rng = random.Random(seed)
        game = self._game(seed)
        operations = (
            ("offer_minion", lambda p: self._offer_minion(game, p, rng)),
            ("offer_spell", lambda p: self._offer_spell(game, p)),
            ("buy", lambda p: self._buy_random_tavern_card(game, p, rng)),
            ("play_minion", lambda p: self._play_random_minion(game, p, rng)),
            ("play_spell", lambda p: self._play_random_spell(game, p, rng)),
            ("sell", lambda p: self._sell_random_minion(game, p, rng)),
            ("destroy", lambda p: self._destroy_random_minion(game, rng)),
            ("resolve", lambda p: bool(game.resolve_queue()) or True),
        )

        for step in range(steps):
            player = rng.choice(game.players)
            op_name, op = rng.choice(operations)
            op(player)
            self._drain_pending(game)
            game.resolve_queue()
            self._assert_integrity(game, seed, step, op_name)
        return self._summary(game)

    def test_randomized_recruit_operations_preserve_engine_invariants(self):
        for seed in range(20):
            with self.subTest(seed=seed):
                self._run_stress(seed)

    def test_randomized_recruit_operations_are_deterministic_by_seed(self):
        self.assertEqual(self._run_stress(101), self._run_stress(101))

    def test_auto_resolve_pending_target_truncates_self_generating_loop(self):
        game = self._game(303)
        game._MAX_AUTO_PENDING_TARGET_RESOLVES = 3
        player = game.players[0]
        target = game.create_minion("EXAMPLE_VANILLA")
        target.controller = player
        target.zone = Zone.PLAY
        player.board.append(target)

        def filter_fn():
            return [target]

        def make_action():
            return TargetedAction(filter_fn, lambda _target: make_action(), label="loop")

        game._pending_targeted_queue.append(make_action())
        game.auto_resolve_pending_target()

        self.assertEqual(game._pending_targeted_queue, [])
        self.assertEqual(game._action_queue, [])
        self.assertEqual(game._queue_truncations, 1)

    def test_death_wave_guard_ignores_clean_queue_without_dead_minions(self):
        game = self._game(404)
        game._check_deaths(game._MAX_DEATH_WAVES + 1, 0)

        self.assertEqual(game._queue_truncations, 0)
        self.assertIsNone(game._last_queue_truncation)


class TestCombatInvariantStress(TestEngineInvariantStress):
    COMBAT_MINION_IDS = (
        "EXAMPLE_VANILLA",
        "EXAMPLE_TAUNT",
        "EXAMPLE_DEATHRATTLE",
    )

    def _combat_minion(self, game, player, rng):
        minion = game.create_minion(rng.choice(self.COMBAT_MINION_IDS))
        attack = rng.randint(1, 8)
        health = rng.randint(1, 12)
        minion.set_tag(GameTag.BASE_ATK, attack)
        minion.set_tag(GameTag.BASE_HEALTH, health)
        minion.set_tag(GameTag.HEALTH, health)
        if rng.random() < 0.25:
            minion.set_tag(GameTag.TAUNT, True)
        if rng.random() < 0.20:
            minion.set_tag(GameTag.DIVINE_SHIELD, True)
            minion.set_tag(GameTag.DIVINE_SHIELD_INTACT, True)
        if rng.random() < 0.18:
            minion.set_tag(GameTag.REBORN, True)
        if rng.random() < 0.12:
            minion.set_tag(GameTag.VENOMOUS, True)
        if rng.random() < 0.10:
            minion.set_tag(GameTag.POISONOUS, True)
        if rng.random() < 0.10:
            minion.set_tag(GameTag.CLEAVE, True)
        if rng.random() < 0.08:
            minion.set_tag(GameTag.WINDFURY, True)
        game.summon(player, minion)
        return minion

    def _build_combat_game(self, seed):
        rng = random.Random(seed)
        game = self._game(seed)
        game.turn = rng.randint(3, 12)
        for player in game.players:
            player.tavern_tier = rng.randint(1, 6)
            player.health = 30
            board_size = rng.randint(1, 7)
            for _ in range(board_size):
                self._combat_minion(game, player, rng)
        game.resolve_queue()
        self._assert_integrity(game, seed, "setup", "combat_setup")
        return game

    def _combat_entity_summary(self, entity):
        return (
            entity.get_tag(GameTag.CARD_ID),
            entity.atk,
            entity.health,
            entity.max_health,
            entity.tech_level,
            bool(entity.dead),
            bool(entity.taunt),
            bool(entity.divine_shield),
            bool(entity.reborn),
            bool(entity.venomous),
            bool(entity.poisonous),
            bool(entity.cleave),
        )

    def _combat_summary(self, game):
        players = []
        for player in game.players:
            players.append(
                (
                    player.health,
                    player.get_tag(GameTag.PLAYSTATE),
                    player.tavern_tier,
                    tuple(self._combat_entity_summary(m) for m in player.board),
                    tuple(self._combat_entity_summary(m) for m in player.hand),
                    tuple(self._combat_entity_summary(m) for m in player.graveyard),
                    tuple(
                        self._combat_entity_summary(m)
                        for m in getattr(player, "last_opponent_board", [])
                    ),
                )
            )
        return (
            tuple(players),
            tuple(
                (
                    event.get("event"),
                    event.get("attacker"),
                    event.get("defender"),
                    event.get("winner"),
                    event.get("survivors_p1"),
                    event.get("survivors_p2"),
                )
                for event in game._combat_event_log
            ),
            tuple(
                (
                    minion.get_tag(GameTag.CARD_ID),
                    minion.atk,
                    minion.health,
                    minion.max_health,
                    minion.dead,
                )
                for minion in game._combat_death_log
            ),
            tuple(
                (
                    minion.get_tag(GameTag.CARD_ID),
                    minion.atk,
                    minion.health,
                    minion.max_health,
                    minion.dead,
                )
                for minion in game._combat_summon_log
            ),
            game._last_queue_truncation,
        )

    def _combat_context(self, game, seed):
        return {
            "seed": seed,
            "queue": [type(action).__name__ for action, _, _ in game._action_queue],
            "pending_targets": [
                type(action).__name__
                for action in getattr(game, "_pending_targeted_queue", [])
            ],
            "pending_choice": (
                type(game._pending_choice).__name__
                if game._pending_choice is not None
                else None
            ),
            "in_combat": game.in_combat,
            "current_opponents": len(game._current_combat_opponents),
            "summary": self._combat_summary(game),
        }

    def _assert_post_combat_clean(self, game, seed):
        errors = validate_game_integrity(game)
        context = self._combat_context(game, seed)
        self.assertEqual(errors, [], context)
        self.assertEqual(game._action_queue, [], context)
        self.assertEqual(game._pending_targeted_queue, [], context)
        self.assertIsNone(game._pending_choice, context)
        self.assertFalse(game.in_combat, context)
        self.assertEqual(game._current_combat_opponents, {}, context)
        self.assertIsNone(game._last_queue_truncation, context)

    def _run_combat_stress(self, seed):
        game = self._build_combat_game(seed)
        p1, p2 = game.players
        original_boards = {
            p1: tuple(p1.board),
            p2: tuple(p2.board),
        }
        game._run_combat(p1, p2)
        self._assert_post_combat_clean(game, seed)
        self.assertEqual(tuple(p1.board), original_boards[p1], self._combat_context(game, seed))
        self.assertEqual(tuple(p2.board), original_boards[p2], self._combat_context(game, seed))
        return self._combat_summary(game)

    def test_randomized_combat_preserves_engine_invariants(self):
        for seed in range(50):
            with self.subTest(seed=seed):
                self._run_combat_stress(seed)

    def test_randomized_combat_is_deterministic_by_seed(self):
        self.assertEqual(self._run_combat_stress(501), self._run_combat_stress(501))


if __name__ == "__main__":
    unittest.main()
