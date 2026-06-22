"""Secret/reaction regression tests."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.heroes  # noqa: F401 - register current heroes/hero powers
import hsrl.cards.minions  # noqa: F401 - register example minions
from hsrl.core.actions import Attack, Buff, PutSecret, UseHeroPower
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Zone
from hsrl.core.game import Game
from hsrl.core.player import Player
from hsrl.core.secret import SecretTriggerResult


class TestSecretsAndReactions(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=11)
        self.game.card_db = CARDS
        self.game._auto_resolve_choices = False
        self.akazamzarak = Player(CARDS.get("TB_BaconShop_HERO_21"), game=self.game)
        self.opponent = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.akazamzarak.gold = 10
        self.opponent.gold = 10
        self.game.players = [self.akazamzarak, self.opponent]

    def _resolve_secret_choice(self, card_id: str):
        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        option_ids = [option[0] for option in choice.options]
        self.assertIn(card_id, option_ids)
        self.game.resolve_pending_choice(option_ids.index(card_id))

    def _hand_minion(self, player):
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.controller = player
        minion.zone = Zone.HAND
        player.hand.append(minion)
        return minion

    def test_akazamzarak_hero_power_puts_chosen_secret_into_secret_zone(self):
        self.game.queue_action(UseHeroPower(self.akazamzarak))
        self.game.resolve_queue()

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertEqual(choice.choice_type, "secret")
        self.assertTrue(all(option[0].startswith("BG_SECRET_") for option in choice.options))

        self._resolve_secret_choice("BG_SECRET_OBJECTION")

        self.assertEqual(len(self.akazamzarak.secrets), 1)
        secret = self.akazamzarak.secrets[0]
        self.assertEqual(secret.get_tag(GameTag.CARD_ID), "BG_SECRET_OBJECTION")
        self.assertIs(secret.controller, self.akazamzarak)
        self.assertEqual(secret.zone, Zone.SECRET)
        self.assertNotIn(secret, self.akazamzarak.hand)

    def test_put_secret_moves_secret_out_of_hand(self):
        secret = self.game.create_spell("BG_SECRET_OBJECTION")
        secret.controller = self.akazamzarak
        secret.zone = Zone.HAND
        self.akazamzarak.hand.append(secret)

        result = self.game.put_secret(self.akazamzarak, secret)

        self.assertTrue(result)
        self.assertEqual(self.akazamzarak.secrets, [secret])
        self.assertNotIn(secret, self.akazamzarak.hand)
        self.assertIs(secret.controller, self.akazamzarak)
        self.assertEqual(secret.zone, Zone.SECRET)

    def test_objection_secret_counters_enemy_minion_before_battlecry(self):
        self.game.queue_action(UseHeroPower(self.akazamzarak))
        self.game.resolve_queue()
        self._resolve_secret_choice("BG_SECRET_OBJECTION")

        played = self._hand_minion(self.opponent)
        played._script_overrides["battlecry"] = lambda source, game: Buff(source, atk=5, health=5)
        battlecry_events = []
        original_broadcast = self.game.broadcast

        def capture(event_name, *args):
            if event_name == "BATTLECRY_TRIGGER":
                battlecry_events.append(args)
            return original_broadcast(event_name, *args)

        self.game.broadcast = capture
        self.game.play_minion(self.opponent, played)

        self.assertEqual(self.akazamzarak.secrets, [])
        self.assertNotIn(played, self.opponent.hand)
        self.assertNotIn(played, self.opponent.board)
        self.assertEqual(played.zone, Zone.REMOVED)
        self.assertFalse(played.dead)
        self.assertEqual(played.atk, 2)
        self.assertEqual(played.max_health, 3)
        self.assertEqual(battlecry_events, [])

    def test_secret_triggers_once_then_allows_later_battlecry(self):
        self.game.queue_action(UseHeroPower(self.akazamzarak))
        self.game.resolve_queue()
        self._resolve_secret_choice("BG_SECRET_OBJECTION")

        first = self._hand_minion(self.opponent)
        second = self._hand_minion(self.opponent)
        second._script_overrides["battlecry"] = lambda source, game: Buff(source, atk=5, health=5)

        self.game.play_minion(self.opponent, first)
        self.game.play_minion(self.opponent, second)

        self.assertNotIn(first, self.opponent.board)
        self.assertIn(second, self.opponent.board)
        self.assertEqual(self.akazamzarak.secrets, [])
        self.assertEqual(second.atk, 7)
        self.assertEqual(second.max_health, 8)

    def test_secret_does_not_trigger_for_non_opponent_in_lobby(self):
        self.game.queue_action(PutSecret(self.akazamzarak, "BG_SECRET_OBJECTION"))
        self.game.resolve_queue()
        third_player = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        third_player.gold = 10
        self.game.players.append(third_player)

        played = self._hand_minion(third_player)
        played._script_overrides["battlecry"] = lambda source, game: Buff(source, atk=5, health=5)

        self.game.play_minion(third_player, played)

        self.assertEqual(len(self.akazamzarak.secrets), 1)
        self.assertIn(played, third_player.board)
        self.assertEqual(played.atk, 7)
        self.assertEqual(played.max_health, 8)

    def test_autodefense_matrix_gives_shield_before_attack_damage(self):
        defender = self.game.create_minion("EXAMPLE_VANILLA")
        defender.controller = self.akazamzarak
        self.game.summon(self.akazamzarak, defender)
        attacker = self.game.create_minion("EXAMPLE_VANILLA")
        attacker.set_tag(GameTag.BASE_ATK, 99)
        attacker.controller = self.opponent
        self.game.summon(self.opponent, attacker)

        self.game.queue_action(PutSecret(self.akazamzarak, "BG_SECRET_AUTODEFENSE_MATRIX"))
        self.game.resolve_queue()

        self.game.queue_action(Attack(attacker, defender))
        self.game.resolve_queue()

        self.assertEqual(self.akazamzarak.secrets, [])
        self.assertFalse(defender.divine_shield)
        self.assertFalse(defender.dead)
        self.assertEqual(defender.health, 3)

    def test_canceling_attack_secret_prevents_attack_resolution(self):
        defender = self.game.create_minion("EXAMPLE_VANILLA")
        defender.controller = self.akazamzarak
        self.game.summon(self.akazamzarak, defender)
        attacker = self.game.create_minion("EXAMPLE_VANILLA")
        attacker.set_tag(GameTag.BASE_ATK, 99)
        attacker.controller = self.opponent
        self.game.summon(self.opponent, attacker)

        scripts = CARDS.get("BG_SECRET_AUTODEFENSE_MATRIX").scripts
        original_trigger = scripts.__dict__["secret_trigger"]

        def cancel_attack(source, game, event_name, acting_player=None,
                          attacker=None, defender=None, **kwargs):
            if event_name == "BEFORE_ATTACK" and defender.controller is source.controller:
                return SecretTriggerResult(cancel=True)
            return None

        scripts.secret_trigger = staticmethod(cancel_attack)
        try:
            self.game.queue_action(PutSecret(self.akazamzarak, "BG_SECRET_AUTODEFENSE_MATRIX"))
            self.game.resolve_queue()

            self.game.queue_action(Attack(attacker, defender))
            self.game.resolve_queue()
        finally:
            scripts.secret_trigger = original_trigger

        self.assertEqual(self.akazamzarak.secrets, [])
        self.assertFalse(defender.dead)
        self.assertEqual(defender.health, 3)
        self.assertFalse(attacker.get_tag(GameTag.EXHAUSTED, False))


if __name__ == "__main__":
    unittest.main()
