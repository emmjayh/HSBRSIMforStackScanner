import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.heroes  # noqa: F401 - register hero powers
import hsrl.cards.minions  # noqa: F401 - register tokens
import hsrl.cards.spells  # noqa: F401 - register upgrade spells
from hsrl.cards.heroes.scripts import JimRaynorScript
from hsrl.core.actions import Destroy
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Zone
from hsrl.core.events import TAVERN_REFRESH
from hsrl.core.game import Game
from hsrl.core.player import Player


UPGRADE_IDS = [
    cid for cid, data in CARDS._cards.items()
    if data.cardtype.name == "SPELL" and cid.startswith("BG31_HERO_801pt")
]


class BattlecruiserTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=0)
        self.game.card_db = CARDS
        self.player = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.opponent = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players.extend([self.player, self.opponent])

    def _battlecruiser(self):
        cruiser = self.game.create_minion("BG31_HERO_801pt")
        self.game.summon(self.player, cruiser)
        self.game.resolve_queue()
        return cruiser

    def _minion(self, player=None, atk=2, health=3):
        owner = player or self.player
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.controller = owner
        minion.zone = Zone.PLAY
        minion.set_tag(GameTag.BASE_ATK, atk)
        minion.set_tag(GameTag.BASE_HEALTH, health)
        minion.set_tag(GameTag.HEALTH, health)
        owner.board.append(minion)
        return minion

    def _play_upgrade(self, card_id):
        spell = self.game.create_spell(card_id)
        spell.controller = self.player
        spell.zone = Zone.HAND
        self.player.hand.append(spell)
        self.game.play_spell(self.player, spell)
        return spell


class TestBattlecruiserRegistration(BattlecruiserTestCase):
    def test_all_current_battlecruiser_upgrades_have_scripts(self):
        self.assertEqual(len(UPGRADE_IDS), 46)
        for card_id in sorted(UPGRADE_IDS):
            with self.subTest(card_id=card_id):
                self.assertIsNotNone(CARDS.get(card_id).scripts)
                self.assertTrue(CARDS.get(card_id).tags.get("is_battlecruiser_upgrade"))


class TestBattlecruiserUpgradeEffects(BattlecruiserTestCase):
    def test_stat_upgrades_use_carddef_values(self):
        cruiser = self._battlecruiser()

        self._play_upgrade("BG31_HERO_801pta")
        self._play_upgrade("BG31_HERO_801ptb2")

        self.assertEqual(cruiser.atk, 2 + 6)
        self.assertEqual(cruiser.health, 2 + 8)

    def test_yamato_and_missile_pod_hit_highest_health_enemy_twice(self):
        cruiser = self._battlecruiser()
        high = self._minion(self.opponent, atk=1, health=20)
        self._minion(self.opponent, atk=1, health=5)

        self._play_upgrade("BG31_HERO_801ptc3")
        self._play_upgrade("BG31_HERO_801pti")
        for action in cruiser.start_of_combat:
            self.game.queue_action(action, source=cruiser)
        self.game.resolve_queue()

        self.assertEqual(high.health, 2)

    def test_yamato_skips_protected_highest_health_enemy(self):
        cruiser = self._battlecruiser()
        legal = self._minion(self.opponent, atk=1, health=20)
        protected = self._minion(self.opponent, atk=1, health=50)
        protected.set_tag(GameTag.STEALTH, True)

        self._play_upgrade("BG31_HERO_801ptc3")
        self._play_upgrade("BG31_HERO_801pti")
        for action in cruiser.start_of_combat:
            self.game.queue_action(action, source=cruiser)
        self.game.resolve_queue()

        self.assertEqual(legal.health, 2)
        self.assertEqual(protected.health, 50)

    def test_rally_and_caduceus_attach_to_battlecruiser(self):
        cruiser = self._battlecruiser()
        ally = self._minion(self.player, atk=2, health=3)

        self._play_upgrade("BG31_HERO_801ptd2")
        self.game.queue_action(cruiser.rally, source=cruiser)
        self.game.resolve_queue()
        self.assertEqual(ally.atk, 2 + 3)

        self._play_upgrade("BG31_HERO_801pte3")
        self.game.queue_action(cruiser.deathrattle, source=cruiser)
        self.game.resolve_queue()
        self.assertEqual(ally.atk, 2 + 3 + 4)
        self.assertEqual(ally.health, 3 + 4)

    def test_ultra_capacitor_reborn_keeps_full_health_and_enchantments(self):
        cruiser = self._battlecruiser()
        self._play_upgrade("BG31_HERO_801pta")
        self._play_upgrade("BG31_HERO_801ptb")
        self._play_upgrade("BG31_HERO_801ptj")

        self.game.queue_action(Destroy(cruiser), source=cruiser)
        self.game.resolve_queue()

        reborn = [m for m in self.player.board if m.get_tag(GameTag.CARD_ID) == "BG31_HERO_801pt"][0]
        self.assertIsNot(reborn, cruiser)
        self.assertFalse(reborn.reborn)
        self.assertEqual(reborn.atk, 2 + 6)
        self.assertEqual(reborn.health, 2 + 6)

    def test_advanced_construction_makes_one_upgrade_free_each_turn(self):
        cruiser = self._battlecruiser()
        self._play_upgrade("BG31_HERO_801ptf")
        self.assertEqual(cruiser.get_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_PER_TURN, 0), 1)

        self.player.gold = 0
        free_spell = self.game.create_spell("BG31_HERO_801pta")
        free_spell.controller = self.player
        free_spell.zone = Zone.TAVERN
        self.player.tavern.append(free_spell)
        self.game.buy_spell(self.player, free_spell)

        self.assertIn(free_spell, self.player.hand)
        self.assertEqual(self.player.get_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_USED, 0), 1)

        paid_spell = self.game.create_spell("BG31_HERO_801ptb")
        paid_spell.controller = self.player
        paid_spell.zone = Zone.TAVERN
        self.player.tavern.append(paid_spell)
        self.game.buy_spell(self.player, paid_spell)
        self.assertNotIn(paid_spell, self.player.hand)

    def test_fortified_bunker_gets_magnetic_mech_at_end_of_turn(self):
        cruiser = self._battlecruiser()
        self._play_upgrade("BG31_HERO_801pth")

        eot = cruiser.end_of_turn
        self.assertIsNotNone(eot)
        for action in eot:
            self.game.queue_action(action, source=cruiser)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 1)
        self.assertTrue(self.player.hand[0].get_tag(GameTag.MAGNETIC, False))


class TestJimRaynorBattlecruiser(BattlecruiserTestCase):
    def test_raynor_starts_with_battlecruiser_and_refresh_adds_upgrade_to_tavern(self):
        JimRaynorScript.on_summon(self.player, self.game)
        self.game.resolve_queue()

        self.assertTrue(
            any(m.get_tag(GameTag.CARD_ID) == "BG31_HERO_801pt" for m in self.player.board)
        )

        self.game.broadcast(TAVERN_REFRESH, self.player)

        self.assertTrue(
            any(card.get_tag("is_battlecruiser_upgrade", False) for card in self.player.tavern)
        )


if __name__ == "__main__":
    unittest.main()
