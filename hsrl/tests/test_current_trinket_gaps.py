import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.minions  # noqa: F401
import hsrl.cards.spells  # noqa: F401
import hsrl.cards.heroes  # noqa: F401
import hsrl.cards.trinkets  # noqa: F401
from hsrl.core.actions import AddToHand, Buff, Destroy, Hit, RemoveMinion, Silence
from hsrl.core.card_db import CARDS
from hsrl.core.enums import CardType, GameTag, Race, Step, Zone
from hsrl.core.game import Game
from hsrl.core.player import Player


class CurrentTrinketGapTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=3)
        self.game.card_db = CARDS
        self.game.init_pool()
        self.player = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.opponent = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players.extend([self.player, self.opponent])

    def _trinket(self, card_id):
        trinket = CARDS.create_trinket(card_id, game=self.game)
        trinket.controller = self.player
        return trinket

    def _queue_result(self, result, source):
        if result is None:
            return
        if isinstance(result, (list, tuple)):
            for action in result:
                self.game.queue_action(action, source=source)
        else:
            self.game.queue_action(result, source=source)

    def _summon_trinket(self, card_id):
        trinket = self._trinket(card_id)
        self.player.trinkets.append(trinket)
        on_summon = getattr(trinket.data.scripts, "on_summon", None)
        result = on_summon(trinket, self.game) if on_summon else None
        self._queue_result(result, trinket)
        self.game.resolve_queue()
        return trinket


class TestTrinketEconomyGaps(CurrentTrinketGapTestCase):
    def test_stuffed_coin_purse_gains_gold_when_reaching_tier_six(self):
        trinket = self._trinket("BG35_MagicItem_814")
        trinket.data.scripts.on_summon(trinket, self.game)

        self.game.broadcast("TAVERN_UPGRADED", self.player, 6)
        self.game.resolve_queue()

        self.assertEqual(self.player.gold, 15)

    def test_orb_of_the_unknown_greater_gets_greater_trinket_and_gold(self):
        self._summon_trinket("BG35_MagicItem_816t")

        self.assertEqual(self.player.gold, 3)
        self.assertTrue(any("t" in t.get_tag(GameTag.CARD_ID, "") for t in self.player.trinkets))

    def test_mysterious_orb_sets_next_trinket_offer_to_lesser(self):
        self._summon_trinket("BG35_MagicItem_818")
        self.assertEqual(self.player.gold, 10)
        self.assertTrue(self.player.get_tag(GameTag.NEXT_TRINKET_LESSER, False))

        self.game.turn = 9
        self.game._offer_trinkets(self.player)

        self.assertEqual(self.player._pending_trinket_slot, GameTag.TRINKET_1)
        self.assertFalse(self.player.get_tag(GameTag.NEXT_TRINKET_LESSER, False))

    def test_gritty_portrait_gets_current_gritty_headhunter(self):
        trinket = self._summon_trinket("BG32_MagicItem_950")
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG31_822")

        action = trinket.data.scripts.start_of_turn(trinket, self.game)
        self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual([card.get_tag(GameTag.CARD_ID) for card in self.player.hand], ["BG31_822", "BG31_822"])

    def test_redeemer_portrait_gets_current_nalaa(self):
        self._summon_trinket("BG30_MagicItem_944")

        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG28_551")

    def test_fridge_magnet_avenge_adds_magnetic_card_to_hand(self):
        trinket = self._trinket("BG30_MagicItem_545")
        action = trinket.data.scripts.avenge(trinket, self.game)

        self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 1)
        card = self.player.hand[0]
        self.assertEqual(card.get_tag(GameTag.CARDTYPE), CardType.MINION)
        self.assertTrue(card.get_tag(GameTag.MAGNETIC, False))

    def test_add_to_hand_auto_registers_data_only_type_5_spell_as_spell(self):
        self.game.queue_action(AddToHand(self.player, "BG30_MagicItem_714t"), source=self.player)
        self.game.resolve_queue()

        card = self.player.hand[0]
        self.assertEqual(card.get_tag(GameTag.CARD_ID), "BG30_MagicItem_714t")
        self.assertEqual(card.data.cardtype, CardType.SPELL)
        self.assertEqual(card.get_tag(GameTag.CARDTYPE), CardType.SPELL)

    def test_maxwell_sticker_gets_buddy_for_current_hero_power(self):
        self.player.set_tag(GameTag.HERO_POWER, "BG20_HERO_100p")

        self._summon_trinket("BG35_MagicItem_803")
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG20_HERO_100_Buddy")

        self.player.hand.clear()
        self._summon_trinket("BG35_MagicItem_803t")
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG20_HERO_100_Buddy_G")
        self.assertTrue(self.player.hand[0].get_tag(GameTag.GOLDEN, False))

    def test_timeworn_candelabra_discovers_two_cost_minor_timewarp_minion(self):
        self._summon_trinket("BG35_MagicItem_823")

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertEqual(minion.get_tag(GameTag.CARDTYPE), 1)
        self.assertEqual(minion.get_tag(GameTag.COST), 2)
        self.assertEqual(minion.tech_level, 3)
        self.assertTrue(minion.get_tag(GameTag.NAME).startswith("Timewarped"))

    def test_greater_timeworn_candelabra_discovers_two_cost_major_timewarp_minion(self):
        self._summon_trinket("BG35_MagicItem_823t")

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertEqual(minion.get_tag(GameTag.CARDTYPE), 1)
        self.assertEqual(minion.get_tag(GameTag.COST), 2)
        self.assertEqual(minion.tech_level, 5)
        self.assertTrue(minion.get_tag(GameTag.NAME).startswith("Timewarped"))

    def test_tickatus_sticker_discovers_darkmoon_prize_on_summon(self):
        self.game._auto_resolve_choices = False

        self._summon_trinket("BG30_MagicItem_707")

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertEqual(choice.choice_type, "discover_prize")
        self.assertEqual(choice.player, self.player)
        self.assertEqual(len(choice.options), 3)


class TestTrinketEventGaps(CurrentTrinketGapTestCase):
    def _board_minion(self, card_id="EXAMPLE_VANILLA", race=None):
        minion = self.game.create_minion(card_id)
        minion.controller = self.player
        minion.zone = Zone.PLAY
        if race is not None:
            minion.set_tag(GameTag.RACE, race)
        self.player.board.append(minion)
        return minion

    def test_all_purpose_kibble_counts_all_type_attackers_as_beasts(self):
        self._summon_trinket("BG32_MagicItem_200")
        attacker = self._board_minion(race=Race.ALL)
        defender = self.game.create_minion("EXAMPLE_VANILLA")
        defender.controller = self.opponent
        defender.zone = Zone.PLAY
        self.opponent.board.append(defender)

        self.game.broadcast("AFTER_ATTACK", attacker, defender)
        self.game.resolve_queue()

        self.assertEqual(attacker.atk, 5)
        self.assertEqual(self.player.trinkets[0].get_tag(GameTag.IMPROVE_COUNTER), 1)

    def test_slamma_sticker_counts_all_type_summons_as_beasts(self):
        trinket = self._trinket("BG30_MagicItem_540")
        self.player.trinkets.append(trinket)
        summoned = self._board_minion(race=Race.ALL)

        result = trinket.data.scripts.on_summon_in_combat(
            trinket,
            self.game,
            summoned=summoned,
        )
        self.game.queue_action(result, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(summoned.atk, 4)

    def test_bassgill_portrait_counts_all_type_summons_as_murlocs(self):
        trinket = self._trinket("BG32_MagicItem_301")
        self.player.trinkets.append(trinket)
        summoned = self._board_minion(race=Race.ALL)

        result = trinket.data.scripts.on_summon_in_combat(
            trinket,
            self.game,
            summoned=summoned,
        )
        self.game.queue_action(result, source=trinket)
        self.game.resolve_queue()

        self.assertTrue(summoned.get_tag(GameTag.DIVINE_SHIELD, False))

    def test_sinstone_sticker_copies_first_two_discovers_each_turn(self):
        self._summon_trinket("BG30_MagicItem_801")

        for card_id in ("BG28_503", "BG28_504", "BG28_512"):
            self.game.broadcast("DISCOVER", self.player, card_id)
            self.game.resolve_queue()

        self.assertEqual([c.get_tag(GameTag.CARD_ID) for c in self.player.hand], ["BG28_503", "BG28_504"])

    def test_minion_bait_adds_two_naga_on_refresh(self):
        self.player.tavern_tier = 6
        self._summon_trinket("BG30_MagicItem_973")

        self.game.refresh_tavern(self.player)
        self.game.resolve_queue()

        naga_count = sum(1 for card in self.player.tavern if getattr(card, "race", None) == Race.NAGA)
        self.assertGreaterEqual(naga_count, 2)

    def test_electrode_attractor_refresh_adds_magnetic_to_tavern_zone(self):
        self._summon_trinket("BG35_MagicItem_743")
        self.player.tavern.clear()

        self.game.broadcast("TAVERN_REFRESH", self.player)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.tavern), 1)
        card = self.player.tavern[0]
        self.assertEqual(card.zone, Zone.TAVERN)
        self.assertIs(card.controller, self.player)
        self.assertTrue(card.get_tag(GameTag.MAGNETIC, False))

    def test_vinespeaker_portrait_enables_health_improvement(self):
        self._summon_trinket("BG35_MagicItem_433")
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG35_437")
        self.assertTrue(self.player.get_tag(GameTag.VINESPEAKER_HEALTH_BONUS, False))

        vinespeaker = self._board_minion("BG35_437")
        _ = vinespeaker.on_summon
        dead_dr = self._board_minion()
        dead_dr.set_tag(GameTag.DEATHRATTLE, True)

        self.game.broadcast("DEATH", dead_dr)
        self.game.resolve_queue()

        self.assertEqual(self.player.get_tag(GameTag.BLOOD_GEM_BONUS_ATK), 1)
        self.assertEqual(self.player.get_tag(GameTag.BLOOD_GEM_BONUS_HEALTH), 1)

    def test_bloodbound_ring_plays_blood_gems_on_divine_shield_minions(self):
        self._summon_trinket("BG35_MagicItem_435")
        shielded = self._board_minion()
        shielded.set_tag(GameTag.DIVINE_SHIELD, True)
        plain = self._board_minion()

        self.game.broadcast("BLOOD_GEM_PLAYED", plain, self.player, 1)
        self.game.resolve_queue()

        self.assertEqual(shielded.atk, 3)
        self.assertEqual(shielded.max_health, 4)
        self.assertEqual(plain.atk, 2)

    def test_deathtouch_apple_reapplies_reborn_to_reborn_undead(self):
        self._summon_trinket("BG35_MagicItem_731")
        original = self._board_minion(race=Race.UNDEAD)
        reborn = self.game.create_minion("EXAMPLE_VANILLA")
        reborn.controller = self.player
        reborn.set_tag(GameTag.RACE, Race.UNDEAD)

        self.game.broadcast("REBORN_TRIGGER", original, reborn)
        self.game.resolve_queue()

        self.assertTrue(reborn.get_tag(GameTag.REBORN, False))
        self.assertEqual(self.player.trinkets[0].get_tag(GameTag.TRINKET_COUNTER), 2)

    def test_sthara_sticker_summons_live_max_stat_demon_once_per_combat(self):
        trinket = self._summon_trinket("BG32_MagicItem_907")
        demon = self._board_minion("BGS_004")
        demon.atk = 17
        demon.max_health = 23
        demon.health = 1
        self.game.step = Step.COMBAT
        self.game.in_combat = True
        self._queue_result(trinket.data.scripts.start_of_combat(trinket, self.game), trinket)

        self.game.queue_action(Destroy(demon), source=demon)
        self.game.resolve_queue()

        self.assertEqual(self.game._queue_truncations, 0)
        self.assertEqual(len(self.player.board), 1)
        summoned = self.player.board[0]
        self.assertEqual(summoned.get_tag(GameTag.CARD_ID), "BGS_004")
        self.assertFalse(summoned.dead)
        self.assertEqual(summoned.atk, 17)
        self.assertEqual(summoned.max_health, 23)
        self.assertEqual(summoned.health, 23)

        self.game.queue_action(Destroy(summoned), source=summoned)
        self.game.resolve_queue()

        self.assertEqual(self.game._queue_truncations, 0)
        self.assertEqual(self.player.board, [])

    def test_sky_golem_portrait_grants_deathrattle_board_buff(self):
        trinket = self._summon_trinket("BG35_MagicItem_740")
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG35_342")
        first = self._board_minion()
        second = self._board_minion()

        trinket.start_of_combat
        trinket.data.scripts.start_of_combat(trinket, self.game)
        deathrattle = first.deathrattle
        for action in deathrattle if isinstance(deathrattle, list) else [deathrattle]:
            self.game.queue_action(action, source=first)
        self.game.resolve_queue()

        self.assertEqual(first.atk, 5)
        self.assertEqual(second.atk, 5)
        self.assertEqual(first.max_health, 6)
        self.assertEqual(second.max_health, 6)

    def test_rylak_portrait_triggers_rylak_deathrattle_at_start_of_combat(self):
        trinket = self._summon_trinket("BG35_MagicItem_834")
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "BG26_801")
        target = self._board_minion()
        rylak = self._board_minion("BG26_801")
        battlecry_neighbor = self._board_minion()
        battlecry_neighbor._script_overrides["battlecry"] = (
            lambda source, game: Buff(target, atk=4, health=4)
        )
        self.player.board.remove(rylak)
        self.player.board.insert(1, rylak)

        action = trinket.data.scripts.start_of_combat(trinket, self.game)
        self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(target.atk, 6)
        self.assertEqual(target.max_health, 7)

    def test_fish_of_nzoth_trinket_summons_golden_fish_with_copied_deathrattle(self):
        trinket = self._trinket("BG30_MagicItem_821t2")
        self.player.trinkets.append(trinket)
        source_dr = self._board_minion("EXAMPLE_DEATHRATTLE")

        action = trinket.data.scripts.start_of_combat(trinket, self.game)
        self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        fish = self.player.board[-1]
        self.assertEqual(fish.get_tag(GameTag.CARD_ID), "TB_BaconUps_307")
        self.assertTrue(fish.is_golden)
        self.assertIsNotNone(fish.deathrattle)

        self.game.queue_action(Silence(source_dr), source=source_dr)
        self.game.resolve_queue()
        self.game.queue_action(RemoveMinion(source_dr, Zone.REMOVED), source=source_dr)
        self.game.resolve_queue()
        self.game.queue_action(Destroy(fish), source=fish)
        self.game.resolve_queue()

        token_ids = [m.get_tag(GameTag.CARD_ID) for m in self.player.board]
        self.assertEqual(token_ids.count("EXAMPLE_TOKEN_1_1"), 1)

    def test_greater_belcher_portrait_buffs_friendly_minion_that_loses_venomous_by_14_14(self):
        self._summon_trinket("BG30_MagicItem_432t")
        venomous = self._board_minion()
        venomous.set_tag(GameTag.VENOMOUS, True)
        venomous.set_tag(GameTag.BASE_ATK, 2)
        venomous.set_tag(GameTag.BASE_HEALTH, 2)
        venomous.set_tag(GameTag.HEALTH, 2)
        target = self.game.create_minion("EXAMPLE_VANILLA")
        target.controller = self.opponent
        target.zone = Zone.PLAY
        target.set_tag(GameTag.BASE_HEALTH, 1)
        target.set_tag(GameTag.HEALTH, 1)
        self.opponent.board.append(target)

        self.game.queue_action(Hit(target, 1, source=venomous), source=venomous)
        self.game.resolve_queue()

        self.assertFalse(venomous.get_tag(GameTag.VENOMOUS, False))
        self.assertEqual(venomous.atk, 16)
        self.assertEqual(venomous.max_health, 16)
        self.assertEqual(venomous.health, 16)

    def test_yulon_sticker_makes_highest_tier_dragon_golden_with_doubled_base_stats(self):
        trinket = self._trinket("BG32_MagicItem_419")
        self.player.trinkets.append(trinket)
        low = self._board_minion(race=Race.DRAGON)
        low.set_tag(GameTag.TECH_LEVEL, 2)
        high = self._board_minion(race=Race.DRAGON)
        high.set_tag(GameTag.TECH_LEVEL, 5)
        high.set_tag(GameTag.BASE_ATK, 5)
        high.set_tag(GameTag.BASE_HEALTH, 7)
        high.set_tag(GameTag.HEALTH, 3)

        trinket.data.scripts.start_of_combat(trinket, self.game)

        self.assertFalse(low.is_golden)
        self.assertTrue(high.is_golden)
        self.assertEqual(high.atk, 10)
        self.assertEqual(high.max_health, 14)
        self.assertEqual(high.health, 14)

    def test_yulon_sticker_counts_all_type_minions_as_dragons(self):
        trinket = self._trinket("BG32_MagicItem_419")
        self.player.trinkets.append(trinket)
        dragon = self._board_minion(race=Race.DRAGON)
        dragon.set_tag(GameTag.TECH_LEVEL, 4)
        all_type = self._board_minion(race=Race.ALL)
        all_type.set_tag(GameTag.TECH_LEVEL, 5)
        all_type.set_tag(GameTag.BASE_ATK, 4)
        all_type.set_tag(GameTag.BASE_HEALTH, 6)
        all_type.set_tag(GameTag.HEALTH, 5)

        trinket.data.scripts.start_of_combat(trinket, self.game)

        self.assertFalse(dragon.is_golden)
        self.assertTrue(all_type.is_golden)
        self.assertEqual(all_type.atk, 8)
        self.assertEqual(all_type.max_health, 12)
        self.assertEqual(all_type.health, 12)

    def test_undead_attack_trinket_counts_all_type_minions_as_undead(self):
        trinket = self._summon_trinket("BG30_MagicItem_547")
        board_all_type = self._board_minion(race=Race.ALL)
        board_non_undead = self._board_minion(race=Race.BEAST)
        hand_all_type = self.game.create_minion("EXAMPLE_VANILLA")
        hand_all_type.controller = self.player
        hand_all_type.zone = Zone.HAND
        hand_all_type.set_tag(GameTag.RACE, Race.ALL)
        self.player.hand.append(hand_all_type)

        result = trinket.data.scripts.on_spell_cast(trinket, self.game)
        for action in result:
            self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(board_all_type.atk, 3)
        self.assertEqual(hand_all_type.atk, 3)
        self.assertEqual(board_non_undead.atk, 2)

    def test_murk_eye_sticker_counts_all_type_minions_as_murlocs(self):
        trinket = self._trinket("BG35_MagicItem_754")
        self.player.trinkets.append(trinket)
        board_all_type = self._board_minion(race=Race.ALL)
        board_non_murloc = self._board_minion(race=Race.BEAST)
        hand_minion = self.game.create_minion("EXAMPLE_VANILLA")
        hand_minion.controller = self.player
        hand_minion.zone = Zone.HAND
        self.player.hand.append(hand_minion)

        result = trinket.data.scripts.start_of_combat(trinket, self.game)
        for action in result:
            self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(board_all_type.atk, 4)
        self.assertEqual(board_non_murloc.atk, 2)

    def test_accord_o_tron_portrait_counts_all_type_minions_as_mechs(self):
        trinket = self._trinket("BG35_MagicItem_742")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_mech = self._board_minion(race=Race.BEAST)
        mech = self._board_minion(race=Race.MECH)

        result = trinket.data.scripts.end_of_turn(trinket, self.game)
        for action in result:
            self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(all_type.atk, 5)
        self.assertEqual(all_type.max_health, 6)
        self.assertEqual(mech.atk, 5)
        self.assertEqual(mech.max_health, 6)
        self.assertEqual(non_mech.atk, 2)
        self.assertEqual(non_mech.max_health, 3)

    def test_stegodon_portrait_counts_all_type_minions_as_beasts(self):
        trinket = self._trinket("BG35_MagicItem_702")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_beast = self._board_minion(race=Race.MURLOC)
        beast = self._board_minion(race=Race.BEAST)

        self._queue_result(trinket.data.scripts.start_of_combat(trinket, self.game), trinket)
        self.game.resolve_queue()

        self.assertTrue(all_type.get_tag(GameTag.DIVINE_SHIELD, False))
        self.assertTrue(beast.get_tag(GameTag.DIVINE_SHIELD, False))
        self.assertFalse(non_beast.get_tag(GameTag.DIVINE_SHIELD, False))

    def test_toxic_stinger_counts_all_type_minions_as_murlocs(self):
        trinket = self._trinket("BG32_MagicItem_111")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_murloc = self._board_minion(race=Race.BEAST)

        self._queue_result(trinket.data.scripts.end_of_turn(trinket, self.game), trinket)
        self.game.resolve_queue()

        self.assertEqual(all_type.atk, 10)
        self.assertEqual(all_type.max_health, 11)
        self.assertTrue(all_type.get_tag(GameTag.VENOMOUS, False))
        self.assertEqual(non_murloc.atk, 2)
        self.assertEqual(non_murloc.max_health, 3)

    def test_mechagon_adapter_counts_all_type_minions_as_mechs(self):
        trinket = self._trinket("BG30_MagicItem_910")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)

        self._queue_result(
            trinket.data.scripts.on_lose_divine_shield(
                trinket,
                self.game,
                minion=all_type,
            ),
            trinket,
        )
        self.game.resolve_queue()

        self.assertTrue(all_type.get_tag(GameTag.DIVINE_SHIELD, False))

    def test_hoggy_bank_counts_all_type_minions_as_quilboar(self):
        trinket = self._trinket("BG30_MagicItem_411")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_quilboar = self._board_minion(race=Race.PIRATE)

        self._queue_result(trinket.data.scripts.start_of_combat(trinket, self.game), trinket)
        self.game.resolve_queue()

        self.assertIn("deathrattle", all_type._script_overrides)
        self.assertNotIn("deathrattle", non_quilboar._script_overrides)
        self._queue_result(all_type.deathrattle, all_type)
        self.game.resolve_queue()
        self.assertEqual(
            [card.get_tag(GameTag.CARD_ID) for card in self.player.hand],
            ["BG20_GEM", "BG20_GEM"],
        )

    def test_frostling_trinket_counts_all_type_minions_as_elementals(self):
        trinket = self._trinket("BG30_MagicItem_952")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_elemental = self._board_minion(race=Race.PIRATE)

        self._queue_result(trinket.data.scripts.start_of_combat(trinket, self.game), trinket)
        self.game.resolve_queue()

        self.assertIn("deathrattle", all_type._script_overrides)
        self.assertNotIn("deathrattle", non_elemental._script_overrides)

    def test_beast_combat_buff_trinket_counts_all_type_minions_as_beasts(self):
        trinket = self._trinket("BG35_MagicItem_701")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_beast = self._board_minion(race=Race.MURLOC)

        self._queue_result(trinket.data.scripts.start_of_combat(trinket, self.game), trinket)
        self.game.resolve_queue()

        self.assertEqual(all_type.atk, 3)
        self.assertEqual(all_type.max_health, 4)
        self.assertEqual(non_beast.atk, 2)
        self.assertEqual(non_beast.max_health, 3)

        summoned = self._board_minion(race=Race.ALL)
        self._queue_result(
            trinket.data.scripts.on_summon_in_combat(
                trinket,
                self.game,
                summoned=summoned,
            ),
            trinket,
        )
        self.game.resolve_queue()

        self.assertEqual(trinket.get_tag(GameTag.IMPROVE_COUNTER, 0), 1)

    def test_summon_counter_counts_all_type_summons_as_beasts(self):
        trinket = self._summon_trinket("BG35_MagicItem_700")
        trinket.set_tag(GameTag.TRINKET_COUNTER, trinket.data.scripts.TARGET - 2)
        summoned = self._board_minion(race=Race.ALL)

        self._queue_result(
            trinket.data.scripts.on_summon_in_combat(
                trinket,
                self.game,
                summoned=summoned,
            ),
            trinket,
        )
        self.game.resolve_queue()

        self.assertEqual(
            trinket.get_tag(GameTag.TRINKET_COUNTER, 0),
            trinket.data.scripts.TARGET - 1,
        )

    def test_dragon_attack_trinket_counts_all_type_attackers_as_dragons(self):
        trinket = self._trinket("BG32_MagicItem_363")
        self.player.trinkets.append(trinket)
        attacker = self._board_minion(race=Race.ALL)

        self._queue_result(
            trinket.data.scripts.on_friendly_attack(
                trinket,
                self.game,
                attacker=attacker,
            ),
            trinket,
        )
        self.game.resolve_queue()

        self.assertTrue(attacker.get_tag(GameTag.DIVINE_SHIELD, False))
        self.assertEqual(trinket.get_tag(GameTag.TRINKET_COUNTER, 0), 1)

    def test_beast_summon_buff_counts_all_type_summons_as_beasts(self):
        trinket = self._trinket("BG35_MagicItem_871")
        self.player.trinkets.append(trinket)
        summoned = self._board_minion(race=Race.ALL)

        self._queue_result(
            trinket.data.scripts.on_summon_in_combat(
                trinket,
                self.game,
                summoned=summoned,
            ),
            trinket,
        )
        self.game.resolve_queue()

        self.assertEqual(summoned.atk, 6)
        self.assertEqual(summoned.max_health, 7)

    def test_naga_deathrattle_trinket_counts_all_type_minions_as_naga(self):
        trinket = self._trinket("BG30_MagicItem_917")
        self.player.trinkets.append(trinket)
        all_type = self._board_minion(race=Race.ALL)
        non_naga = self._board_minion(race=Race.PIRATE)

        self._queue_result(trinket.data.scripts.start_of_combat(trinket, self.game), trinket)
        self.game.resolve_queue()

        self.assertIsNotNone(all_type.deathrattle)
        self.assertIsNone(non_naga.deathrattle)

    def test_on_play_naga_trinket_counts_all_type_played_cards_as_naga(self):
        trinket = self._trinket("BG30_MagicItem_919")
        self.player.trinkets.append(trinket)
        played = self._board_minion(race=Race.ALL)

        self._queue_result(
            trinket.data.scripts.on_play(trinket, self.game, played_card=played),
            trinket,
        )
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 1)

    def test_on_play_elemental_discount_counts_all_type_played_cards_as_elementals(self):
        trinket = self._trinket("BG30_MagicItem_979")
        self.player.trinkets.append(trinket)
        played = self._board_minion(race=Race.ALL)

        self._queue_result(
            trinket.data.scripts.on_play(trinket, self.game, played_card=played),
            trinket,
        )
        self.game.resolve_queue()

        self.assertEqual(self.player.get_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 0), 1)

    def test_on_play_demon_trinket_counts_all_type_played_cards_as_demons(self):
        trinket = self._summon_trinket("BG32_MagicItem_887")
        played = self._board_minion(race=Race.ALL)
        starting_health = self.player.health
        starting_armor = self.player.armor

        self._queue_result(
            trinket.data.scripts.on_play(trinket, self.game, played_card=played),
            trinket,
        )
        self.game.resolve_queue()

        self.assertEqual(self.player.health, starting_health)
        self.assertEqual(self.player.armor, starting_armor - 1)

    def test_gold_pendant_makes_eligible_minion_golden_immediately_and_repeats(self):
        first = self._board_minion()
        first.set_tag(GameTag.TECH_LEVEL, 4)
        first.set_tag(GameTag.BASE_ATK, 3)
        first.set_tag(GameTag.BASE_HEALTH, 4)
        first.set_tag(GameTag.HEALTH, 4)
        ineligible = self._board_minion()
        ineligible.set_tag(GameTag.TECH_LEVEL, 5)
        ineligible.set_tag(GameTag.BASE_ATK, 9)
        ineligible.set_tag(GameTag.BASE_HEALTH, 9)
        ineligible.set_tag(GameTag.HEALTH, 9)

        trinket = self._summon_trinket("BG32_MagicItem_951")

        self.assertTrue(first.is_golden)
        self.assertEqual(first.atk, 6)
        self.assertEqual(first.max_health, 8)
        self.assertFalse(ineligible.is_golden)

        second = self._board_minion()
        second.set_tag(GameTag.TECH_LEVEL, 4)
        second.set_tag(GameTag.BASE_ATK, 2)
        second.set_tag(GameTag.BASE_HEALTH, 5)
        second.set_tag(GameTag.HEALTH, 5)

        result = trinket.data.scripts.start_of_turn(trinket, self.game)
        if result is not None:
            self.game.queue_action(result, source=trinket)
        self.game.resolve_queue()

        self.assertTrue(second.is_golden)
        self.assertEqual(second.atk, 4)
        self.assertEqual(second.max_health, 10)

    def test_demonic_tapestry_marks_highest_tier_tavern_minion_for_health_cost(self):
        trinket = self._summon_trinket("BG35_MagicItem_152")
        low_demon = self.game.create_minion("EXAMPLE_VANILLA")
        low_demon.controller = self.player
        low_demon.zone = Zone.TAVERN
        low_demon.set_tag(GameTag.RACE, Race.DEMON)
        low_demon.set_tag(GameTag.TECH_LEVEL, 1)
        low_demon.set_tag(GameTag.COST, 3)
        high_mech = self.game.create_minion("EXAMPLE_VANILLA")
        high_mech.controller = self.player
        high_mech.zone = Zone.TAVERN
        high_mech.set_tag(GameTag.RACE, Race.MECH)
        high_mech.set_tag(GameTag.TECH_LEVEL, 5)
        high_mech.set_tag(GameTag.COST, 3)
        self.player.tavern.extend([low_demon, high_mech])

        for _ in range(3):
            result = trinket.data.scripts.on_tavern_refresh(trinket, self.game)
            if result is not None:
                self.game.queue_action(result, source=trinket)
            self.game.resolve_queue()

        self.assertFalse(low_demon.get_tag(GameTag.HEALTH_COST_DEMON, False))
        self.assertTrue(high_mech.get_tag(GameTag.HEALTH_COST_DEMON, False))
        self.assertEqual(self.player.get_tag(GameTag.HEALTH_COST_DEMON, 0), 0)

        self.player.gold = 0
        old_health = self.player.health
        self.game.buy_minion(self.player, high_mech)
        self.game.resolve_queue()

        self.assertNotIn(high_mech, self.player.tavern)
        self.assertIn(high_mech, self.player.hand)
        self.assertEqual(self.player.health, old_health - 3)

    def test_bewitched_ribbon_uses_combat_stat_line_while_in_combat(self):
        self._summon_trinket("BG35_MagicItem_923")
        minion = self._board_minion()

        self.game.broadcast("TAVERN_SPELL_CAST", None, self.player)
        self.game.resolve_queue()

        self.assertEqual(minion.atk, 3)
        self.assertEqual(minion.max_health, 4)

        self.game.in_combat = True
        self.game.broadcast("TAVERN_SPELL_CAST", None, self.player)
        self.game.resolve_queue()

        self.assertEqual(minion.atk, 6)
        self.assertEqual(minion.max_health, 6)

    def test_soul_fermenter_resummons_destroyed_leftmost_minions_after_board_empties(self):
        trinket = self._summon_trinket("BG35_MagicItem_732")
        first = self._board_minion("EXAMPLE_VANILLA")
        second = self._board_minion("EXAMPLE_MAGNETIC")
        third = self._board_minion("BG26_801")

        action = trinket.data.scripts.start_of_combat(trinket, self.game)
        self.game.queue_action(action, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(
            [m.get_tag(GameTag.CARD_ID) for m in self.player.board],
            [
                first.get_tag(GameTag.CARD_ID),
                second.get_tag(GameTag.CARD_ID),
                third.get_tag(GameTag.CARD_ID),
            ],
        )
        self.assertTrue(all(not m.dead for m in self.player.board))


if __name__ == "__main__":
    unittest.main()
