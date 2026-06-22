"""Strategic recruit policy tests."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.anomalies  # noqa: F401
import hsrl.cards.heroes  # noqa: F401
import hsrl.cards.minions  # noqa: F401
import hsrl.cards.rewards  # noqa: F401
import hsrl.cards.spells  # noqa: F401
import hsrl.cards.trinkets  # noqa: F401
from hsrl.agents.combo_packages import combo_state_trace
from hsrl.agents.strategic_policy import StrategicRecruitPolicy
from hsrl.agents.smart_strategic_policy import SmartStrategicPolicy
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Race, State, Zone
from hsrl.core.game import Game
from hsrl.core.player import Player
from tools.run_benchmark import summarize_composition, summarize_decisions


class StrategicPolicyTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=7)
        self.game.card_db = CARDS
        self.game.init_pool()
        self.player = Player(CARDS.get("EXAMPLE_HERO"), game=self.game)
        self.player.set_tag(GameTag.HERO_POWER_USED, True)
        self.game.players = [self.player]
        self.policy = StrategicRecruitPolicy()

    def _board_minion(self, card_id: str, race: Race | None = None):
        minion = self.game.create_minion(card_id)
        if race is not None:
            minion.set_tag(GameTag.RACE, race)
        self.game.summon(self.player, minion)
        return minion

    def _tavern_card(self, card_id: str):
        card = self.game.create_minion(card_id)
        card.controller = self.player
        card.zone = Zone.TAVERN
        self.player.tavern.append(card)
        return card

    def test_minion_score_rewards_pairs_and_tribe_context(self):
        self._board_minion("EXAMPLE_VANILLA")
        self._board_minion("EXAMPLE_VANILLA")

        pair_copy = self.game.create_minion("EXAMPLE_VANILLA")
        unrelated = self.game.create_minion("EXAMPLE_TAUNT")

        self.assertGreater(
            self.policy.score_minion(pair_copy, self.player),
            self.policy.score_minion(unrelated, self.player),
        )

        clean_game = Game([], seed=8)
        clean_game.card_db = CARDS
        clean_player = Player(CARDS.get("EXAMPLE_HERO"), game=clean_game)
        clean_game.players = [clean_player]
        murloc = self.game.create_minion("EXAMPLE_BATTLECRY")

        self._board_minion("EXAMPLE_BATTLECRY")
        self._board_minion("EXAMPLE_BATTLECRY")
        self.assertGreater(
            self.policy.score_minion(murloc, self.player),
            self.policy.score_minion(murloc, clean_player),
        )

    def test_discover_scoring_prefers_pair_without_mutating_game_entities(self):
        self._board_minion("EXAMPLE_VANILLA")
        self._board_minion("EXAMPLE_VANILLA")
        before_next_id = self.game._next_entity_id

        pair_score = self.policy.score_discover_option(
            self.game,
            self.player,
            ("EXAMPLE_VANILLA", "Vanilla Test Minion"),
            "minion",
        )
        taunt_score = self.policy.score_discover_option(
            self.game,
            self.player,
            ("EXAMPLE_TAUNT", "Taunt Test Minion"),
            "minion",
        )

        self.assertGreater(pair_score, taunt_score)
        self.assertEqual(self.game._next_entity_id, before_next_id)

    def test_combo_scoring_rewards_payoff_after_anchor(self):
        goldrinn = self.game.create_minion("BGS_018")
        base_combo = self.policy._score_minion_breakdown(goldrinn, self.player).get("combo", 0.0)

        self._board_minion("BG25_354")
        anchored_combo = self.policy._score_minion_breakdown(goldrinn, self.player).get("combo", 0.0)

        self.assertGreater(anchored_combo, base_combo)
        self.assertGreater(
            self.policy.score_minion(goldrinn, self.player),
            self.policy.score_minion(self.game.create_minion("EXAMPLE_VANILLA"), self.player),
        )

    def test_combo_intents_are_recorded_in_policy_state_trace(self):
        self._board_minion("BG25_354")

        trace = self.policy._state_trace(self.player)
        package_keys = {row["key"] for row in trace["combo_intents"]}

        self.assertIn("deathrattle_chain", package_keys)
        self.assertEqual(combo_state_trace(self.player)[0]["key"], "deathrattle_chain")

    def test_discover_scoring_prefers_combo_payoff_after_anchor(self):
        self._board_minion("BG25_354")

        payoff_score = self.policy.score_discover_option(
            self.game,
            self.player,
            ("BGS_018", "Goldrinn, the Great Wolf"),
            "minion",
        )
        vanilla_score = self.policy.score_discover_option(
            self.game,
            self.player,
            ("EXAMPLE_VANILLA", "Vanilla Test Minion"),
            "minion",
        )

        self.assertGreater(payoff_score, vanilla_score)

    def test_composition_summary_records_combo_packages(self):
        self._board_minion("BG25_354")
        self._board_minion("BGS_018")

        composition = summarize_composition(self.player, include_board_cards=True)
        package_keys = {row["key"] for row in composition["combo_packages"]}

        self.assertIn("deathrattle_chain", package_keys)

    def test_composition_summary_treats_single_all_type_as_splash(self):
        for _ in range(6):
            self._board_minion("EXAMPLE_VANILLA", Race.PIRATE)
        self._board_minion("EXAMPLE_TAUNT", Race.ALL)

        composition = summarize_composition(self.player, include_board_cards=True)

        self.assertEqual(composition["key"], "pirate")
        self.assertEqual(composition["label"], "Pirate")
        self.assertEqual(composition["tribes"]["all"], 1)

    def test_composition_summary_uses_all_type_mix_at_two_splashes(self):
        for _ in range(5):
            self._board_minion("EXAMPLE_VANILLA", Race.PIRATE)
        self._board_minion("EXAMPLE_TAUNT", Race.ALL)
        self._board_minion("EXAMPLE_BATTLECRY", Race.ALL)

        composition = summarize_composition(self.player, include_board_cards=True)

        self.assertEqual(composition["key"], "pirate+all")
        self.assertEqual(composition["label"], "Pirate / All")

    def test_composition_summary_labels_split_off_type_mix(self):
        for _ in range(5):
            self._board_minion("EXAMPLE_VANILLA", Race.PIRATE)
        self._board_minion("EXAMPLE_TAUNT", Race.BEAST)
        self._board_minion("EXAMPLE_BATTLECRY", Race.MECH)

        composition = summarize_composition(self.player, include_board_cards=True)

        self.assertEqual(composition["key"], "pirate+mixed")
        self.assertEqual(composition["label"], "Pirate / Mixed")

    def test_positioning_frontloads_combat_keywords(self):
        vanilla = self._board_minion("EXAMPLE_VANILLA")
        venomous = self._board_minion("EXAMPLE_VENOMOUS")
        cleave = self._board_minion("EXAMPLE_CLEAVE")

        self.player.board[:] = [vanilla, venomous, cleave]
        self.game._update_zone_positions(self.player.board)
        self.policy._position_board(self.game, self.player)

        self.assertIs(self.player.board[0], cleave)
        self.assertLess(self.player.board.index(venomous), self.player.board.index(vanilla))

    def test_auto_turn_buys_synergy_pair_over_larger_body(self):
        self._board_minion("EXAMPLE_VANILLA")
        self._board_minion("EXAMPLE_VANILLA")
        bigger_body = self._tavern_card("EXAMPLE_TAUNT")
        pair_copy = self._tavern_card("EXAMPLE_VANILLA")
        self.player.gold = 3
        self.player.set_tag(GameTag.TAVERN_UPGRADE_COST, 99)

        self.game.recruit_policy_name = "strategic"
        self.game._auto_player_turn(self.player)

        self.assertNotIn(pair_copy, self.player.tavern)
        self.assertIn(bigger_body, self.player.tavern)

    def test_decision_trace_records_purchase_context(self):
        self._board_minion("EXAMPLE_VANILLA")
        self._board_minion("EXAMPLE_VANILLA")
        self._tavern_card("EXAMPLE_TAUNT")
        self._tavern_card("EXAMPLE_VANILLA")
        self.player.gold = 3
        self.player.set_tag(GameTag.TAVERN_UPGRADE_COST, 99)
        self.game._policy_trace_enabled = True
        self.game._policy_trace_limit = 20

        self.policy.play_turn(self.game, self.player)

        traces = getattr(self.game, "_policy_decision_traces", [])
        purchase = next(row for row in traces if row["decision"] == "purchase")
        self.assertEqual(purchase["reason"], "best_affordable_candidate")
        self.assertGreaterEqual(len(purchase["alternatives"]), 2)
        self.assertEqual(purchase["chosen"]["entity"]["card_id"], "EXAMPLE_VANILLA")
        self.assertIn("duplicate", purchase["chosen"]["breakdown"])
        self.assertIn("board_score", purchase["state"])

    def test_turn_timer_limits_generated_spell_chain(self):
        self.policy.turn_timer_base_seconds = 3.0
        self.policy.turn_timer_seconds_per_turn = 0.0
        self.policy.turn_timer_max_seconds = 3.0
        self.policy.turn_timer_action_seconds = {
            **self.policy.turn_timer_action_seconds,
            "play_spell": 1.0,
        }
        self.player.gold = 0
        for _ in range(10):
            spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
            spell.controller = self.player
            spell.zone = Zone.HAND
            self.player.hand.append(spell)

        self.policy.play_turn(self.game, self.player)

        timer = self.player._last_recruit_timer_summary
        self.assertTrue(timer["exhausted"])
        self.assertEqual(timer["actions"].get("play_spell"), 3)
        self.assertEqual(timer["denied_actions"].get("play_spell"), 1)
        self.assertEqual(self.player.get_tag(GameTag.TAVERN_SPELLS_CAST_THIS_TURN, 0), 3)

        decisions = summarize_decisions(self.player)
        self.assertEqual(decisions["turn_timer"]["exhausted_turns"], 1)
        self.assertEqual(decisions["turn_timer"]["denied_actions"].get("play_spell"), 1)

    def test_weighted_policy_can_deemphasize_pair_bonus(self):
        self._board_minion("EXAMPLE_VANILLA")
        self._board_minion("EXAMPLE_VANILLA")
        pair_copy = self.game.create_minion("EXAMPLE_VANILLA")

        default_score = self.policy.score_minion(pair_copy, self.player)
        no_pair_policy = StrategicRecruitPolicy(weights={"duplicate": 0.35})
        reduced_score = no_pair_policy.score_minion(pair_copy, self.player)

        self.assertLess(reduced_score, default_score)

    def test_game_uses_player_specific_recruit_policy(self):
        class MarkerPolicy:
            def __init__(self):
                self.called = False

            def play_turn(self, game, player):
                self.called = True
                player.gold = 0

        marker = MarkerPolicy()
        self.player.recruit_policy = marker
        self.player.gold = 3

        self.game._auto_player_turn(self.player)

        self.assertTrue(marker.called)

    def test_core_auto_turn_accepts_smart_policy_name(self):
        self.game.recruit_policy_name = "smart"
        self.player.gold = 0

        self.game._auto_player_turn(self.player)

        self.assertIsInstance(self.game._strategic_recruit_policy, SmartStrategicPolicy)

    def test_smart_lookahead_does_not_leak_game_listeners(self):
        policy = SmartStrategicPolicy()
        tarecgosa = self._tavern_card("BG21_015")
        self.player.gold = 3
        self.player.set_tag(GameTag.TAVERN_UPGRADE_COST, 99)
        before_listeners = len(self.game._event_listeners)

        candidate = policy._best_purchase_candidate(self.game, self.player)

        self.assertIsNotNone(candidate)
        self.assertIs(tarecgosa.controller, self.player)
        self.assertEqual(len(self.game._event_listeners), before_listeners)
        self.assertIn(tarecgosa, self.player.tavern)

    def test_full_game_smoke_runs_with_strategic_policy(self):
        hero_ids = [
            "EXAMPLE_HERO",
            "EXAMPLE_HERO_FREEZE",
            "EXAMPLE_HERO_COPY",
            "EXAMPLE_HERO_SPELL",
            "EXAMPLE_HERO_AURA",
            "EXAMPLE_HERO_DIG",
            "EXAMPLE_HERO_ROTATION",
            "EXAMPLE_HERO_SOC",
        ]
        game = Game.create_game(hero_ids, apply_anomaly=False, seed=99)
        game.recruit_policy_name = "strategic"

        winner = game.run_full_game(max_turns=4)

        self.assertEqual(game.state, State.COMPLETE)
        self.assertIn(winner, game.players)


class AgentRollbackTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=17)
        self.game.card_db = CARDS
        self.player = Player(CARDS.get("EXAMPLE_HERO"), game=self.game)
        self.game.players = [self.player]

    def _board_minion(self, atk=2, health=3):
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.set_tag(GameTag.BASE_ATK, atk)
        minion.set_tag(GameTag.BASE_HEALTH, health)
        minion.set_tag(GameTag.HEALTH, health)
        self.game.summon(self.player, minion)
        return minion

    def _hand_minion(self):
        minion = self.game.create_minion("EXAMPLE_TAUNT")
        minion.controller = self.player
        minion.zone = Zone.HAND
        self.player.hand.append(minion)
        return minion

    def _tavern_minion(self):
        minion = self.game.create_minion("EXAMPLE_BATTLECRY")
        minion.controller = self.player
        minion.zone = Zone.TAVERN
        self.player.tavern.append(minion)
        return minion

    def _assert_reusable_rollback(self, save_fn, restore_fn):
        board_minion = self._board_minion()
        self._hand_minion()
        self._tavern_minion()
        saved = save_fn(self.player)

        restore_fn(self.player, saved)
        self.player.board[0].set_tag(GameTag.BASE_ATK, 99)
        self.player.board[0].set_tag(GameTag.BASE_HEALTH, 99)
        self.player.board[0].set_tag(GameTag.HEALTH, 99)
        self.player.hand.clear()
        self.player.tavern.clear()
        self.player.set_tag(GameTag.BATTLECRY_DOUBLED, True)
        self.player._until_next_turn_restore_values[GameTag.BATTLECRY_DOUBLED] = False

        restore_fn(self.player, saved)

        restored = self.player.board[0]
        self.assertIs(restored, board_minion)
        self.assertEqual(restored.atk, 2)
        self.assertEqual(restored.max_health, 3)
        self.assertEqual(restored.health, 3)
        self.assertEqual(len(self.player.hand), 1)
        self.assertEqual(len(self.player.tavern), 1)
        self.assertFalse(self.player.get_tag(GameTag.BATTLECRY_DOUBLED, False))
        self.assertEqual(self.player._until_next_turn_restore_values, {})

    def _assert_game_level_rollback(self, save_fn, restore_fn):
        attacker = self._board_minion()
        defender = self._board_minion()
        self.game._pending_venomous_hits = [(attacker, defender)]
        saved = save_fn(self.player)

        first_rolls = [self.game.rng.randrange(1000000) for _ in range(5)]
        self.game._pending_venomous_hits.clear()

        restore_fn(self.player, saved)

        second_rolls = [self.game.rng.randrange(1000000) for _ in range(5)]
        self.assertEqual(second_rolls, first_rolls)
        self.assertEqual(self.game._pending_venomous_hits, [(attacker, defender)])

    def test_agent_rollback_helpers_restore_reusable_deep_state(self):
        from hsrl.agents import agent_utils, mcts_agent, search_agent

        helpers = [
            ("agent_utils", agent_utils.save_player_state, agent_utils.restore_player_state),
            ("mcts_agent", mcts_agent._save_player, mcts_agent._restore_player),
            ("search_agent", search_agent._save_player, search_agent._restore_player),
        ]
        try:
            from hsrl.agents import nn_mcts_agent
        except ModuleNotFoundError:
            nn_mcts_agent = None
        if nn_mcts_agent is not None:
            helpers.append((
                "nn_mcts_agent",
                nn_mcts_agent._save_player,
                nn_mcts_agent._restore_player,
            ))
        for name, save_fn, restore_fn in helpers:
            with self.subTest(name=name):
                self.setUp()
                self._assert_reusable_rollback(save_fn, restore_fn)

    def test_agent_rollback_helpers_restore_game_level_state(self):
        from hsrl.agents import agent_utils, mcts_agent, search_agent

        helpers = [
            ("agent_utils", agent_utils.save_player_state, agent_utils.restore_player_state),
            ("mcts_agent", mcts_agent._save_player, mcts_agent._restore_player),
            ("search_agent", search_agent._save_player, search_agent._restore_player),
        ]
        try:
            from hsrl.agents import nn_mcts_agent
        except ModuleNotFoundError:
            nn_mcts_agent = None
        if nn_mcts_agent is not None:
            helpers.append((
                "nn_mcts_agent",
                nn_mcts_agent._save_player,
                nn_mcts_agent._restore_player,
            ))
        for name, save_fn, restore_fn in helpers:
            with self.subTest(name=name):
                self.setUp()
                self._assert_game_level_rollback(save_fn, restore_fn)


if __name__ == "__main__":
    unittest.main()
