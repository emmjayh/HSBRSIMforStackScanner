import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.minions  # noqa: F401 - register pool and tokens
import hsrl.cards.spells  # noqa: F401 - register tavern spells
import hsrl.cards.trinkets  # noqa: F401 - register trinkets
from hsrl.core.actions import Buff
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Race, Zone
from hsrl.core.events import COMBAT_END, DEATH, START_OF_COMBAT, TURN_END
from hsrl.core.game import Game
from hsrl.core.player import Player


class OrdinaryTavernSpellTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=0)
        self.game.card_db = CARDS
        self.player = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.opponent = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players.extend([self.player, self.opponent])

    def _spell(self, card_id):
        spell = self.game.create_spell(card_id)
        spell.controller = self.player
        spell.zone = Zone.HAND
        return spell

    def _run_spell_script(self, card_id, combat=False):
        spell = self._spell(card_id)
        action = spell.on_play
        old_combat = self.game.in_combat
        self.game.in_combat = combat
        if action is not None:
            if isinstance(action, (list, tuple)):
                for item in action:
                    self.game.queue_action(item, source=spell)
            else:
                self.game.queue_action(action, source=spell)
        self.game.resolve_queue()
        self.game.in_combat = old_combat
        return spell

    def _run_spell_script_on_target(self, card_id, target):
        spell = self._spell(card_id)
        action = spell.on_play
        self.assertIsNotNone(action)
        self.game.queue_action(action, source=spell)
        self.game.resolve_queue()
        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(target, candidates)
        self.game.resolve_pending_target(candidates.index(target))
        return spell

    def _minion(self, card_id="EXAMPLE_VANILLA", player=None, race=None):
        owner = player or self.player
        minion = self.game.create_minion(card_id)
        minion.controller = owner
        minion.zone = Zone.PLAY
        if race is not None:
            minion.set_tag(GameTag.RACE, race)
        owner.board.append(minion)
        return minion

    def _tavern_card(self, card_id, spell=False):
        card = self.game.create_spell(card_id) if spell else self.game.create_minion(card_id)
        card.controller = self.player
        card.zone = Zone.TAVERN
        self.player.tavern.append(card)
        return card


class TestDelayedOrdinarySpells(OrdinaryTavernSpellTestCase):
    def test_scavenge_for_parts_gets_magnetic_minion_for_three_turns(self):
        self._run_spell_script("BG28_600")

        for _ in range(3):
            self.game.broadcast(TURN_END, self.game.turn)
            self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 3)
        self.assertTrue(all(card.get_tag(GameTag.MAGNETIC, False) for card in self.player.hand))

        self.game.broadcast(TURN_END, self.game.turn)
        self.game.resolve_queue()
        self.assertEqual(len(self.player.hand), 3)

    def test_guzzle_the_goop_buffs_dragons_for_three_turns(self):
        dragon = self._minion(race=Race.DRAGON)
        beast = self._minion(race=Race.BEAST)

        self._run_spell_script("BG28_602")
        for _ in range(3):
            self.game.broadcast(TURN_END, self.game.turn)
            self.game.resolve_queue()

        self.assertEqual(dragon.atk, 2 + 12)
        self.assertEqual(beast.atk, 2)

    def test_raptors_revenge_gets_beast_after_four_friendly_deaths_and_expires(self):
        self._run_spell_script("BG33_819")
        self.game.in_combat = True

        for _ in range(4):
            dead = self._minion()
            self.game.broadcast(DEATH, dead)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 1)
        self.assertEqual(self.player.hand[0].race, Race.BEAST)

        self.game.broadcast(COMBAT_END, self.game.turn)
        self.game.resolve_queue()
        for _ in range(4):
            dead = self._minion()
            self.game.broadcast(DEATH, dead)
        self.game.resolve_queue()
        self.game.in_combat = False

        self.assertEqual(len(self.player.hand), 1)


class TestBoardAndTavernOrdinarySpells(OrdinaryTavernSpellTestCase):
    def test_toxic_tumbleweed_summons_tumbling_assassin(self):
        self._run_spell_script("BG28_641")

        self.game.broadcast(START_OF_COMBAT, self.player)
        self.game.resolve_queue()

        assassins = [
            m for m in self.player.board
            if m.get_tag(GameTag.CARD_ID) == "BG28_641t"
        ]
        self.assertEqual(len(assassins), 1)
        self.assertTrue(assassins[0].get_tag(GameTag.VENOMOUS, False))

    def test_fluidity_swaps_board_minion_with_tavern_minion(self):
        board_minion = self._minion("EXAMPLE_VANILLA")
        tavern_minion = self._tavern_card("EXAMPLE_MAGNETIC")
        events = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            events.append(name)
            return original_broadcast(name, *args)

        self.game.broadcast = capture

        self._run_spell_script("BG28_612", combat=True)

        self.assertIn(tavern_minion, self.player.board)
        self.assertIn(board_minion, self.player.tavern)
        self.assertNotIn(board_minion, self.player.board)
        self.assertNotIn("SUMMON", events)

    def test_ritual_of_growth_replaces_tavern_cards_with_tier_higher_cards(self):
        old_minion = self._tavern_card("EXAMPLE_VANILLA")
        old_spell = self._tavern_card("BG28_503", spell=True)

        self._run_spell_script("BG28_812")

        self.assertEqual(len(self.player.tavern), 2)
        self.assertTrue(all(card.get_tag(GameTag.TECH_LEVEL) == 2 for card in self.player.tavern))
        self.assertTrue(all(card not in self.player.tavern for card in (old_minion, old_spell)))

    def test_echoing_roar_grants_stackable_end_of_turn_buff(self):
        target = self._minion()

        self._run_spell_script("BG28_814", combat=True)
        self.game._trigger_end_of_turn()
        self.game.resolve_queue()
        self.assertEqual(target.atk, 4)
        self.assertEqual(target.health, 5)

        self._run_spell_script("BG28_814", combat=True)
        self.game._trigger_end_of_turn()
        self.game.resolve_queue()
        self.assertEqual(target.atk, 8)
        self.assertEqual(target.health, 9)


class TestAllTypeOrdinaryTavernSpellMatching(OrdinaryTavernSpellTestCase):
    def test_shifting_tide_treats_all_type_as_naga_for_extra_repeats(self):
        all_type = self._minion(race=Race.ALL)

        self._run_spell_script_on_target("BG32_815", all_type)

        self.assertEqual(all_type.atk, 2 + 4)
        self.assertEqual(all_type.max_health, 3 + 4)

    def test_deepwater_clan_counts_all_type_as_murloc_and_stacks_on_target(self):
        all_type = self._minion(race=Race.ALL)
        murloc = self._minion(race=Race.MURLOC)
        beast = self._minion(race=Race.BEAST)

        self._run_spell_script_on_target("BG35_149", all_type)

        self.assertEqual(all_type.atk, 2 + 4)
        self.assertEqual(all_type.max_health, 3 + 4)
        self.assertEqual(murloc.atk, 2 + 2)
        self.assertEqual(murloc.max_health, 3 + 2)
        self.assertEqual(beast.atk, 2)
        self.assertEqual(beast.max_health, 3)

    def test_queens_command_treats_all_type_as_naga_for_second_buff(self):
        all_type = self._minion(race=Race.ALL)
        beast = self._minion(race=Race.BEAST)

        self._run_spell_script("BG35_922")

        self.assertEqual(all_type.atk, 2 + 4)
        self.assertEqual(all_type.max_health, 3 + 4)
        self.assertEqual(beast.atk, 2 + 2)
        self.assertEqual(beast.max_health, 3 + 2)

    def test_mounting_avalanche_treats_all_type_as_leftmost_elemental(self):
        sold = self._minion(race=Race.BEAST)
        all_type = self._minion(race=Race.ALL)

        self._run_spell_script_on_target("BG33_899", sold)

        self.assertTrue(sold.dead)
        self.assertEqual(all_type.atk, 2 + 2)
        self.assertEqual(all_type.max_health, 3 + 3)

    def test_butchering_treats_all_type_as_undead_target_and_buff_recipient(self):
        all_type_target = self._minion(race=Race.ALL)
        all_type_target.set_tag(GameTag.TECH_LEVEL, 5)
        all_type_target.set_tag(GameTag.BASE_ATK, 80)
        undead = self._minion(race=Race.UNDEAD)
        all_type_recipient = self._minion(race=Race.ALL)
        hand_undead = self.game.create_minion("EXAMPLE_VANILLA")
        hand_undead.controller = self.player
        hand_undead.zone = Zone.HAND
        hand_undead.set_tag(GameTag.RACE, Race.UNDEAD)
        self.player.hand.append(hand_undead)

        self._run_spell_script_on_target("BG28_604", all_type_target)

        self.assertTrue(all_type_target.dead)
        self.assertEqual(undead.atk, 2 + 5)
        self.assertEqual(all_type_recipient.atk, 2 + 5)
        self.assertEqual(hand_undead.atk, 2 + 5)

        future_undead = self.game.create_minion("EXAMPLE_VANILLA")
        future_undead.controller = self.player
        future_undead.set_tag(GameTag.RACE, Race.UNDEAD)
        self.assertEqual(future_undead.atk, 2 + 5)


class TestChoiceOpponentAndTrinketSpells(OrdinaryTavernSpellTestCase):
    def test_gem_day_improves_one_blood_gem_axis(self):
        self._run_spell_script("BG31_893")

        total_bonus = (
            self.player.get_tag(GameTag.BLOOD_GEM_BONUS_ATK, 0)
            + self.player.get_tag(GameTag.BLOOD_GEM_BONUS_HEALTH, 0)
        )
        self.assertEqual(total_bonus, 1)

    def test_cry_foul_gets_plain_copy_from_last_opponent_warband(self):
        opponent_minion = self.game.create_minion("EXAMPLE_VANILLA")
        opponent_minion.controller = self.opponent
        opponent_minion.zone = Zone.PLAY
        self.game.queue_action(Buff(opponent_minion, atk=20, health=20), source=opponent_minion)
        self.game.resolve_queue()
        self.player.last_opponent_board = [opponent_minion]

        self._run_spell_script("BG30_800")

        self.assertEqual(len(self.player.hand), 1)
        copied = self.player.hand[0]
        self.assertEqual(copied.get_tag(GameTag.CARD_ID), "EXAMPLE_VANILLA")
        self.assertEqual(copied.atk, 2)
        self.assertEqual(copied.health, 3)

    def test_timewarp_trinket_spells_offer_correct_pending_slots(self):
        self.player.gold = 99

        self._run_spell_script("BG34_Trinket_1st_Spell")
        self.assertEqual(len(self.player._pending_trinket_offers), 4)
        self.assertEqual(self.player._pending_trinket_slot, GameTag.TRINKET_1)
        self.assertTrue(self.game.buy_trinket(self.player, 0))
        self.assertTrue(self.player.has_tag(GameTag.TRINKET_1))
        self.assertFalse(self.player.has_tag(GameTag.TRINKET_2))

        self._run_spell_script("BG34_Trinket_2nd_Spell")
        self.assertEqual(len(self.player._pending_trinket_offers), 4)
        self.assertEqual(self.player._pending_trinket_slot, GameTag.TRINKET_2)


if __name__ == "__main__":
    unittest.main()
