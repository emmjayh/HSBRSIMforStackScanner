import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.heroes  # noqa: F401 - register hero powers
import hsrl.cards.minions  # noqa: F401 - register minions and tokens
import hsrl.cards.spells  # noqa: F401 - register tavern spells
from hsrl.core.actions import Buff, MAX_HAND_SIZE, _is_valid_pool_card
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Race, Zone
from hsrl.core.events import START_OF_COMBAT, TAVERN_REFRESH, TURN_BEGIN
from hsrl.core.generated_cards import ensure_bg_card_registered
from hsrl.core.game import Game
from hsrl.core.player import Player


class TimewarpTavernSpellTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=1)
        self.game.card_db = CARDS
        self.game.init_pool()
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

    def _buy_shop_spell(self, card_id):
        spell = self.game.create_spell(card_id)
        spell.controller = self.player
        spell.zone = Zone.TAVERN
        self.player.tavern.append(spell)
        self.player.gold = 99
        self.game.buy_spell(self.player, spell)
        return spell

    def _minion(self, card_id="EXAMPLE_VANILLA", race=None):
        minion = self.game.create_minion(card_id)
        minion.controller = self.player
        minion.zone = Zone.PLAY
        if race is not None:
            minion.set_tag(GameTag.RACE, race)
        self.player.board.append(minion)
        return minion

    def _fill_hand(self):
        while len(self.player.hand) < MAX_HAND_SIZE:
            filler = self.game.create_minion("EXAMPLE_VANILLA")
            filler.controller = self.player
            filler.zone = Zone.HAND
            self.player.hand.append(filler)

    def _play_murloc_from_hand(self):
        murloc = self.game.create_minion("EXAMPLE_VANILLA")
        murloc.controller = self.player
        murloc.zone = Zone.HAND
        murloc.set_tag(GameTag.RACE, Race.MURLOC)
        self.player.hand.append(murloc)
        self.game.play_minion(self.player, murloc)
        self.game.resolve_queue()


class TestCastWhenBoughtAndHeroPowers(TimewarpTavernSpellTestCase):
    def test_power_spell_casts_when_bought_and_sets_secondary_hero_power(self):
        spell = self._buy_shop_spell("BG34_HeroPowerSpell_003")

        self.assertNotIn(spell, self.player.hand)
        self.assertEqual(
            self.player.get_tag(GameTag.SECONDARY_HERO_POWER_ID),
            "TB_BaconShop_HP_086",
        )
        self.assertEqual(self.player.get_tag(GameTag.SECONDARY_HERO_POWER_COST), 0)

    def test_power_of_rakanishu_grants_passive_tavern_spell_bonus(self):
        self._buy_shop_spell("BG34_HeroPowerSpell_022")

        self.assertEqual(
            self.player.get_tag(GameTag.SECONDARY_HERO_POWER_ID),
            "TB_BaconShop_HP_085t",
        )
        self.assertEqual(self.player.get_tag(GameTag.TAVERN_SPELL_ATK_BONUS), 1)
        self.assertEqual(self.player.get_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS), 1)

    def test_timewarped_armor_stash_casts_when_bought(self):
        spell = self._buy_shop_spell("BG34_Treasure_934")

        self.assertNotIn(spell, self.player.hand)
        self.assertEqual(self.player.armor, 10)

    def test_timewarped_investment_tracks_next_timewarp_chronum_bonus(self):
        self._buy_shop_spell("BG34_Treasure_300")

        self.assertEqual(self.player.get_tag(GameTag.NEXT_TIMEWARP_CHRONUM_BONUS), 1)

    def test_exit_timewarped_tavern_saves_current_chronum(self):
        self.player.set_tag(GameTag.CHRONUM, 2)

        self._buy_shop_spell("BG34_BlackMarket_Skip")

        self.assertEqual(self.player.get_tag(GameTag.CHRONUM), 0)
        self.assertEqual(self.player.get_tag(GameTag.SAVED_CHRONUM), 2)


class TestTimewarpBoardAndHandEffects(TimewarpTavernSpellTestCase):
    def test_cloning_device_summons_exact_copy(self):
        original = self._minion()
        self.game.queue_action(Buff(original, atk=5, health=7), source=original)
        self.game.resolve_queue()

        self._run_spell_script("BG34_Treasure_302", combat=True)

        self.assertEqual(len(self.player.board), 2)
        clone = self.player.board[1]
        self.assertEqual(clone.get_tag(GameTag.CARD_ID), original.get_tag(GameTag.CARD_ID))
        self.assertEqual(clone.atk, original.atk)
        self.assertEqual(clone.max_health, original.max_health)

    def test_rat_in_a_cage_buffs_then_doubles_stats(self):
        target = self._minion()

        self._run_spell_script("BG34_Treasure_905", combat=True)

        self.assertEqual(target.atk, 8)
        self.assertEqual(target.max_health, 10)

    def test_bouncer_buffs_and_grants_taunt(self):
        target = self._minion()

        self._run_spell_script("BG34_Treasure_906", combat=True)

        self.assertEqual(target.atk, 8)
        self.assertEqual(target.max_health, 9)
        self.assertTrue(target.get_tag(GameTag.TAUNT, False))

    def test_timewarped_conch_copies_murloc_only(self):
        murloc = self._minion(race=Race.MURLOC)

        self._run_spell_script("BG34_Treasure_951", combat=True)

        self.assertEqual(len(self.player.board), 2)
        self.assertEqual(self.player.board[1].get_tag(GameTag.CARD_ID), murloc.get_tag(GameTag.CARD_ID))


class TestTimewarpRepeatAndEconomyEffects(TimewarpTavernSpellTestCase):
    def test_timewarped_ring_repeats_at_start_of_turn(self):
        self._run_spell_script("BG34_Treasure_608")
        self.assertEqual([c.get_tag(GameTag.CARD_ID) for c in self.player.hand], ["BG28_168"])

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(
            [c.get_tag(GameTag.CARD_ID) for c in self.player.hand],
            ["BG28_168", "BG28_168"],
        )

    def test_timewarped_apples_casts_after_refresh(self):
        self._run_spell_script("BG34_Treasure_620")

        self.game.broadcast(TAVERN_REFRESH, self.player)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.tavern_buffs), 1)
        self.assertEqual(self.player.tavern_buffs[0].atk, 1)
        self.assertEqual(self.player.tavern_buffs[0].health, 2)
        self.assertEqual(self.player.get_tag(GameTag.TAVERN_SPELLS_CAST_THIS_TURN, 0), 1)
        self.assertEqual(self.player.get_tag(GameTag.LAST_SPELL_CARD_ID), "BG28_966")

    def test_timewarped_bananas_fill_hand_and_improve_tavern_spells(self):
        self._run_spell_script("BG34_Treasure_912")

        self.assertEqual(len(self.player.hand), 10)
        self.assertTrue(all(c.get_tag(GameTag.CARD_ID) == "BG28_897" for c in self.player.hand))
        self.assertEqual(self.player.get_tag(GameTag.TAVERN_SPELL_ATK_BONUS), 3)
        self.assertEqual(self.player.get_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS), 3)

    def test_timewarped_new_recruit_refreshes_to_seven_total_cards(self):
        self.player.tavern_tier = 3

        self._run_spell_script("BG34_Treasure_917")
        self.player.tavern.clear()
        self.game.refresh_tavern(self.player)

        self.assertTrue(self.player.get_tag(GameTag.ALWAYS_7_TAVERN_CARDS, False))
        self.assertEqual(len(self.player.tavern), 7)
        minions = [
            card for card in self.player.tavern
            if card.get_tag(GameTag.CARDTYPE) == 1
        ]
        self.assertTrue(minions)
        self.assertTrue(all(m.atk >= m.get_tag(GameTag.BASE_ATK, 0) + 2 for m in minions))

    def test_timewarped_strike_oil_persists_max_gold_bonus(self):
        self.player.set_tag(GameTag.MAX_GOLD, 6)
        self.player.gold = 0

        self._run_spell_script("BG34_Treasure_932")
        self.game.resolve_queue()

        self.assertEqual(self.player.get_tag(GameTag.MAX_GOLD_BONUS), 4)
        self.assertEqual(self.player.get_tag(GameTag.MAX_GOLD), 10)
        self.assertEqual(self.player.gold, 4)


class TestTimewarpDiscoverEffects(TimewarpTavernSpellTestCase):
    def test_generated_timewarp_cards_do_not_leak_into_normal_minion_pool(self):
        data = ensure_bg_card_registered(self.game, "BG34_Giant_001")

        self.assertIsNotNone(data)
        self.assertTrue(data.tags.get(GameTag.GENERATED_CARD, False))
        self.assertFalse(_is_valid_pool_card("BG34_Giant_001"))

    def test_time_snap_discovers_one_cost_major_timewarp_minion(self):
        self._run_spell_script("BG34_270")

        self.assertEqual(len(self.player.hand), 1)
        card = self.player.hand[0]
        self.assertEqual(card.get_tag(GameTag.CARDTYPE), 1)
        self.assertEqual(card.get_tag(GameTag.COST), 1)
        self.assertEqual(card.tech_level, 5)
        self.assertTrue(card.get_tag(GameTag.NAME).startswith("Timewarped"))

    def test_pending_timewarp_discover_respects_hand_filling_before_choice(self):
        self.game._auto_resolve_choices = False
        while len(self.player.hand) < MAX_HAND_SIZE - 1:
            filler = self.game.create_minion("EXAMPLE_VANILLA")
            filler.controller = self.player
            filler.zone = Zone.HAND
            self.player.hand.append(filler)

        self._run_spell_script("BG34_270")
        self.assertIsNotNone(self.game._pending_choice)

        final_filler = self.game.create_minion("EXAMPLE_VANILLA")
        final_filler.controller = self.player
        final_filler.zone = Zone.HAND
        self.player.hand.append(final_filler)

        self.game.resolve_pending_choice(0)

        self.assertEqual(len(self.player.hand), MAX_HAND_SIZE)
        self.assertFalse(
            any(card.get_tag(GameTag.NAME).startswith("Timewarped")
                for card in self.player.hand)
        )

    def test_timewarped_beanstalk_discovers_locked_one_cost_major_timewarp_card(self):
        self._run_spell_script("BG34_Treasure_301")

        self.assertEqual(len(self.player.hand), 1)
        card = self.player.hand[0]
        self.assertEqual(card.get_tag(GameTag.COST), 1)
        self.assertEqual(card.tech_level, 5)
        self.assertEqual(card.get_tag(GameTag.LOCKED_IN_HAND_TURNS), 1)

    def test_timewarped_scroll_transforms_in_hand_into_minor_two_cost_card(self):
        spell = self._spell("BG34_Treasure_610")
        self.player.hand.append(spell)

        self.game._trigger_start_of_turn()
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 1)
        card = self.player.hand[0]
        self.assertNotEqual(card.get_tag(GameTag.CARD_ID), "BG34_Treasure_610")
        self.assertEqual(card.get_tag(GameTag.COST), 2)
        self.assertEqual(card.tech_level, 3)
        self.assertTrue(card.get_tag(GameTag.NAME).startswith("Timewarped"))

    def test_timewarped_revelation_discovers_minor_one_and_two_cost_minions(self):
        self._run_spell_script("BG34_Treasure_953")

        self.assertEqual(len(self.player.hand), 2)
        self.assertEqual({card.get_tag(GameTag.COST) for card in self.player.hand}, {1, 2})
        self.assertTrue(all(card.get_tag(GameTag.CARDTYPE) == 1 for card in self.player.hand))
        self.assertTrue(all(card.tech_level == 3 for card in self.player.hand))

    def test_timewarped_master_thief_uses_previous_game_warband_snapshot(self):
        self.player.previous_game_warband = [
            {"card_id": "EXAMPLE_VANILLA", "atk": 9, "health": 11, "keywords": ["TAUNT"]}
        ]

        self._run_spell_script("BG34_Treasure_902")

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertEqual(minion.atk, 9)
        self.assertEqual(minion.max_health, 11)
        self.assertTrue(minion.get_tag(GameTag.TAUNT, False))

    def test_previous_warband_discover_registers_in_hand_listener(self):
        self.game._auto_resolve_choices = False
        self.player.previous_game_warband = [
            {"card_id": "BG26_137", "atk": 3, "health": 3}
        ]

        self._run_spell_script("BG34_Treasure_902")
        self.assertIsNotNone(self.game._pending_choice)
        self.game.resolve_pending_choice(0)

        bream = next(card for card in self.player.hand
                     if card.get_tag(GameTag.CARD_ID) == "BG26_137")
        base_atk = bream.atk
        base_health = bream.max_health

        self._play_murloc_from_hand()

        self.assertEqual(bream.atk, base_atk + 5)
        self.assertEqual(bream.max_health, base_health + 5)

    def test_timewarped_thief_sets_previous_game_warband_minion_to_twenty_twenty(self):
        self.player.previous_game_warband = [
            {"card_id": "EXAMPLE_VANILLA", "atk": 9, "health": 11}
        ]

        self._run_spell_script("BG34_Treasure_966")

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertEqual(minion.atk, 20)
        self.assertEqual(minion.max_health, 20)

    def test_fandrals_fortune_discovers_choose_one_card_with_both_effects(self):
        self._run_spell_script("BG31_892")

        self.assertEqual(len(self.player.hand), 1)
        self.assertTrue(self.player.hand[0].get_tag(GameTag.CHOOSE_ONE_BOTH, False))
        self.assertIn("Choose One", self.player.hand[0].get_tag(GameTag.TEXT, ""))

    def test_timewarped_secrecy_discovers_golden_tier_seven(self):
        self._run_spell_script("BG34_Treasure_625")

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertEqual(minion.tech_level, 7)
        self.assertTrue(minion.is_golden)

    def test_timewarped_ritual_discovers_two_tier_seven_minions(self):
        self._run_spell_script("BG34_Treasure_919")

        self.assertEqual(len(self.player.hand), 2)
        self.assertTrue(all(card.tech_level == 7 for card in self.player.hand))

    def test_timewarped_corpse_discovers_deathrattle_minion_with_reborn(self):
        self._run_spell_script("BG34_Treasure_937")

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertTrue(minion.get_tag(GameTag.DEATHRATTLE, False))
        self.assertTrue(minion.get_tag(GameTag.REBORN, False))

    def test_timewarped_evolution_transforms_and_sets_stats(self):
        target = self._minion()

        self._run_spell_script("BG34_Treasure_933", combat=True)

        transformed = self.player.board[0]
        self.assertIsNot(transformed, target)
        self.assertEqual(transformed.tech_level, 6)
        self.assertEqual(transformed.atk, 30)
        self.assertEqual(transformed.max_health, 30)

    def test_choose_one_both_resolves_all_choices_with_source_preserved(self):
        target = self._minion()
        spell = self._spell("BG30_117t")
        spell.set_tag(GameTag.CHOOSE_ONE_BOTH, True)

        self.game.queue_action(spell.on_play, source=spell)
        self.game.resolve_queue()

        self.assertEqual(target.atk, 6)
        self.assertEqual(target.max_health, 7)


class TestHandOfDeios(TimewarpTavernSpellTestCase):
    def test_hand_of_deios_triggers_random_friendly_battlecry(self):
        target = self._minion()

        source_minion = self._minion()
        source_minion._script_overrides["battlecry"] = (
            lambda source, game: Buff(target, atk=4, health=4)
        )

        self._run_spell_script("BG34_991")
        self.game.broadcast(START_OF_COMBAT, self.player)
        self.game.resolve_queue()

        self.assertEqual(target.atk, 6)
        self.assertEqual(target.max_health, 7)


if __name__ == "__main__":
    unittest.main()
