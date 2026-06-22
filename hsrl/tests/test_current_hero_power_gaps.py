import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.heroes  # noqa: F401
import hsrl.cards.minions  # noqa: F401
import hsrl.cards.spells  # noqa: F401
import hsrl.cards.trinkets  # noqa: F401
from hsrl.core.actions import BuffEnchantment, Hit
from hsrl.core.card_db import CARDS
from hsrl.core.enums import CardType, GameTag, Race, Zone
from hsrl.core.events import AFTER_ATTACK, AVENGE_TRIGGER, START_OF_COMBAT, TURN_BEGIN
from hsrl.core.generated_cards import ensure_bg_card_registered
from hsrl.core.game import Game
from hsrl.core.player import Player


class CurrentHeroPowerGapTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=2)
        self.game.card_db = CARDS
        self.game.init_pool()
        self.player = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.opponent = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players.extend([self.player, self.opponent])

    def _run_hero_power(self, card_id):
        script = CARDS.get(card_id).scripts
        action = script.hero_power(self.player, self.game)
        if action is not None:
            self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

    def _queue_result(self, result, source=None):
        if result is None:
            return
        if isinstance(result, (list, tuple)):
            for action in result:
                self.game.queue_action(action, source=source or self.player)
        else:
            self.game.queue_action(result, source=source or self.player)
        self.game.resolve_queue()


class TestAllTypeHeroPowerTribeMatching(CurrentHeroPowerGapTestCase):
    def _all_type_minion(self):
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.set_tag(GameTag.RACE, Race.ALL)
        minion.controller = self.player
        return minion

    def test_pirate_parrrrty_counts_all_type_minions_as_pirates_for_discount(self):
        script = CARDS.get("TB_BaconShop_HP_072").scripts
        script.on_summon(self.player, self.game)
        self.player.set_tag(GameTag.HERO_POWER_COST, 3)

        self.game.broadcast("MINION_BOUGHT", self._all_type_minion(), self.player)
        self.game.resolve_queue()

        self.assertEqual(self.player.hero_power_cost, 2)

    def test_im_the_capn_now_counts_all_type_minions_as_pirates_for_gold(self):
        script = CARDS.get("BG26_HERO_101p").scripts
        script.on_summon(self.player, self.game)
        self.player.set_tag(GameTag.GOLD, 5)

        old_gold = self.player.gold
        self.game.broadcast("MINION_BOUGHT", self._all_type_minion(), self.player)
        self.game.resolve_queue()

        self.assertEqual(self.player.gold, old_gold + 1)

    def test_build_an_undead_includes_all_type_minions_in_discover_pool(self):
        card_id = "TEST_ALL_TYPE_UNDEAD_DISCOVER_POOL"
        original_card = CARDS._cards.get(card_id)
        original_script = CARDS._scripts.get(card_id)
        CARDS.register(
            card_id=card_id,
            name="Test All-Type Undead Pool Minion",
            cardtype=CardType.MINION,
            race=Race.ALL,
            tech_level=3,
            tags={GameTag.BASE_ATK: 3, GameTag.BASE_HEALTH: 3},
        )
        try:
            action = CARDS.get("BG25_HERO_100p").scripts.hero_power(self.player, self.game)
            self.assertIsNotNone(action)
            self.assertIn(card_id, action._card_id_filter_set)
        finally:
            if original_card is None:
                CARDS._cards.pop(card_id, None)
            else:
                CARDS._cards[card_id] = original_card
            if original_script is None:
                CARDS._scripts.pop(card_id, None)
            else:
                CARDS._scripts[card_id] = original_script

    def test_buff_friendly_mech_counts_all_type_minion_as_mech(self):
        from hsrl.cards.heroes.scripts import BuffFriendlyMechScript

        all_type = self._all_type_minion()
        all_type.zone = Zone.PLAY
        self.player.board.append(all_type)

        action = BuffFriendlyMechScript.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertEqual(all_type.atk, 4)
        self.assertEqual(all_type.max_health, 5)

    def test_azshara_counts_all_type_minions_as_naga_for_transform(self):
        from hsrl.cards.heroes.scripts import AzsharaNagaTransformScript

        all_type = self._all_type_minion()
        all_type.zone = Zone.PLAY
        self.player.board.append(all_type)
        AzsharaNagaTransformScript.on_summon(self.player, self.game)

        for _ in range(3):
            self.game.broadcast("MINION_PLAYED", all_type, self.player)
            self.game.resolve_queue()

        self.assertEqual(all_type.atk, 4)
        self.assertEqual(all_type.max_health, 5)


class TestGalewingDelayedRoutes(CurrentHeroPowerGapTestCase):
    def test_westfall_gets_random_one_cost_tavern_spell_after_one_turn(self):
        self.game.turn = 1
        self._run_hero_power("BG20_HERO_283p_t1")

        self.game.turn = 2
        self.game.process_deferred_actions()

        self.assertEqual(len(self.player.hand), 1)
        spell = self.player.hand[0]
        self.assertEqual(spell.get_tag(GameTag.CARDTYPE), CardType.SPELL)
        self.assertEqual(spell.tech_level, 1)

    def test_eastern_plaguelands_discovers_minion_from_current_tier_after_three_turns(self):
        self.player.tavern_tier = 4
        self.game.turn = 1
        self._run_hero_power("BG20_HERO_283p_t3")

        self.game.turn = 4
        self.game.process_deferred_actions()

        self.assertEqual(len(self.player.hand), 1)
        minion = self.player.hand[0]
        self.assertEqual(minion.get_tag(GameTag.CARDTYPE), CardType.MINION)
        self.assertEqual(minion.tech_level, 4)


class TestNetherPortal(CurrentHeroPowerGapTestCase):
    def test_nether_portal_adds_two_demons_to_owners_hand_on_turn_begin(self):
        script = CARDS.get("TB_BaconShop_HP_036t").scripts
        script.on_summon(self.player, self.game)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 2)
        self.assertTrue(all(card.race == Race.DEMON for card in self.player.hand))


class TestBattleBrand(CurrentHeroPowerGapTestCase):
    def test_battle_brand_counts_battlecry_tag_without_resolving_battlecry(self):
        script = CARDS.get("TB_BaconShop_HP_048").scripts
        script.on_summon(self.player, self.game)
        self.player.gold = 99

        for card_id in ("BG28_303", "BG23_002", "BG23_017", "BG24_009", "BG25_011"):
            minion = self.game.create_minion(card_id)
            minion.zone = Zone.TAVERN
            self.player.tavern.append(minion)
            self.game.buy_minion(self.player, minion)
            self.assertIs(minion.controller, self.player)

        self.game.resolve_queue()

        self.assertTrue(
            any(card.get_tag(GameTag.CARD_ID) == "TB_BaconUps_045" for card in self.player.hand)
        )


class TestEjectHeroPower(CurrentHeroPowerGapTestCase):
    def test_eject_removes_tavern_minion_and_all_pool_copies(self):
        card_id = self.game.minion_pool.draw(1, count=1)[0]
        minion = self.game.create_minion(card_id)
        minion.controller = self.player
        minion.zone = Zone.TAVERN
        self.player.tavern.append(minion)

        before = self.game.minion_pool.available_count(card_id)
        self.assertGreater(before, 0)

        script = CARDS.get("BG31_Anomaly_117t").scripts
        script.on_summon(self.player, self.game)
        action = script.hero_power(self.player, self.game)
        self.game.in_combat = True
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()
        self.game.in_combat = False

        self.assertNotIn(minion, self.player.tavern)
        self.assertEqual(self.game.minion_pool.available_count(card_id), 0)
        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER_EXTRA_USES), 1)

        self.player.set_tag(GameTag.HERO_POWER_EXTRA_USES, 0)
        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER_EXTRA_USES), 1)


class TestLockAndLoad(CurrentHeroPowerGapTestCase):
    def test_lock_and_load_removes_tavern_minion_and_fires_attack_next_combat(self):
        loaded = self.game.create_minion("EXAMPLE_VANILLA")
        loaded.controller = self.player
        loaded.zone = Zone.TAVERN
        self.player.tavern.append(loaded)
        enemy = self.game.create_minion("EXAMPLE_VANILLA")
        enemy.controller = self.opponent
        enemy.zone = Zone.PLAY
        self.opponent.board.append(enemy)

        script = CARDS.get("BG22_HERO_000p_Alt").scripts
        action = script.hero_power(self.player, self.game)
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()
        self.game.resolve_pending_target(0)
        self.game.resolve_queue()

        self.assertNotIn(loaded, self.player.tavern)
        self.game.broadcast(START_OF_COMBAT, self.player)
        self.game.resolve_queue()

        self.assertEqual(enemy.health, 1)

    def test_lock_and_load_skips_protected_random_enemy_targets(self):
        loaded = self.game.create_minion("EXAMPLE_VANILLA")
        loaded.controller = self.player
        loaded.zone = Zone.TAVERN
        self.player.tavern.append(loaded)
        legal = self.game.create_minion("EXAMPLE_VANILLA")
        legal.controller = self.opponent
        legal.zone = Zone.PLAY
        legal.set_tag(GameTag.HEALTH, 10)
        self.opponent.board.append(legal)
        protected = self.game.create_minion("EXAMPLE_VANILLA")
        protected.controller = self.opponent
        protected.zone = Zone.PLAY
        protected.set_tag(GameTag.HEALTH, 10)
        protected.set_tag(GameTag.UNTARGETABLE, True)
        self.opponent.board.append(protected)

        script = CARDS.get("BG22_HERO_000p_Alt").scripts
        action = script.hero_power(self.player, self.game)
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()
        self.game.resolve_pending_target(0)
        self.game.resolve_queue()

        self.game.broadcast(START_OF_COMBAT, self.player)
        self.game.resolve_queue()

        self.assertEqual(legal.health, 8)
        self.assertEqual(protected.health, 10)


class TestTeronMark(CurrentHeroPowerGapTestCase):
    def test_teron_marks_selected_minion_and_resummons_exact_copy(self):
        skipped = self.game.create_minion("EXAMPLE_VANILLA")
        skipped.controller = self.player
        skipped.zone = Zone.PLAY
        self.player.board.append(skipped)
        selected = self.game.create_minion("EXAMPLE_TRIPLE")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        selected.add_buff(BuffEnchantment(atk=7, health=8))
        self.player.board.append(selected)
        selected_atk = selected.atk
        selected_health = selected.max_health

        script = CARDS.get("BG25_HERO_103p").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(skipped, candidates)
        self.assertIn(selected, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertFalse(getattr(skipped, "_teron_marked", False))
        self.assertTrue(getattr(selected, "_teron_marked", False))

        self._queue_result(script.start_of_combat(self.player, self.game))

        copies = [
            m for m in self.player.board
            if m.get_tag(GameTag.CARD_ID) == "EXAMPLE_TRIPLE"
        ]
        self.assertEqual(len(copies), 1)
        self.assertIsNot(copies[0], selected)
        self.assertEqual(copies[0].atk, selected_atk)
        self.assertEqual(copies[0].max_health, selected_health)
        self.assertFalse(copies[0].dead)


class TestMaievLock(CurrentHeroPowerGapTestCase):
    def test_maiev_lock_targets_selected_tavern_card_without_death_or_graveyard(self):
        skipped = self.game.create_minion("EXAMPLE_VANILLA")
        skipped.controller = self.player
        skipped.zone = Zone.TAVERN
        self.player.tavern.append(skipped)
        locked = self.game.create_minion("EXAMPLE_TRIPLE")
        locked.controller = self.player
        locked.zone = Zone.TAVERN
        self.player.tavern.append(locked)
        script = CARDS.get("TB_BaconShop_HP_068").scripts
        script.on_summon(self.player, self.game)

        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        self.assertEqual(self.game.get_pending_target_domain(), "tavern")
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(skipped, candidates)
        self.assertIn(locked, candidates)

        self.game.resolve_pending_target(candidates.index(locked))

        self.assertNotIn(locked, self.player.tavern)
        self.assertIn(skipped, self.player.tavern)
        self.assertEqual(locked.zone, Zone.REMOVED)
        self.assertFalse(locked.dead)
        self.assertNotIn(locked, self.player.graveyard)

        self.game.broadcast(TURN_BEGIN, self.player)
        self.game.resolve_queue()
        self.assertEqual(len(self.player.hand), 0)

        self.game.broadcast(TURN_BEGIN, self.player)
        self.game.resolve_queue()
        self.assertEqual(len(self.player.hand), 1)
        self.assertEqual(self.player.hand[0].get_tag(GameTag.CARD_ID), "EXAMPLE_TRIPLE")


class TestJandiceSwap(CurrentHeroPowerGapTestCase):
    def test_jandice_targets_selected_non_golden_friendly_and_random_tavern_minion(self):
        left = self.game.create_minion("EXAMPLE_VANILLA")
        left.controller = self.player
        left.zone = Zone.PLAY
        self.player.board.append(left)
        selected = self.game.create_minion("EXAMPLE_TRIPLE")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        self.player.board.append(selected)
        golden = self.game.create_minion("EXAMPLE_VANILLA")
        golden.controller = self.player
        golden.zone = Zone.PLAY
        golden.set_tag(GameTag.GOLDEN, True)
        self.player.board.append(golden)

        tavern_minion = self.game.create_minion("EXAMPLE_VANILLA")
        tavern_minion.controller = self.player
        tavern_minion.zone = Zone.TAVERN
        self.player.tavern.append(tavern_minion)

        script = CARDS.get("TB_BaconShop_HP_084").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(left, candidates)
        self.assertIn(selected, candidates)
        self.assertNotIn(golden, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertEqual(self.player.board, [left, tavern_minion, golden])
        self.assertEqual([m.zone_position for m in self.player.board], [0, 1, 2])
        self.assertNotIn(selected, self.player.board)
        self.assertIn(selected, self.player.tavern)
        self.assertEqual(selected.zone, Zone.TAVERN)
        self.assertEqual(tavern_minion.zone, Zone.PLAY)


class TestHooktuskDiscover(CurrentHeroPowerGapTestCase):
    def test_hooktusk_targets_selected_eligible_friendly_for_lower_tier_discover(self):
        ineligible = self.game.create_minion("EXAMPLE_VANILLA")
        ineligible.controller = self.player
        ineligible.zone = Zone.PLAY
        ineligible.set_tag(GameTag.TECH_LEVEL, 1)
        self.player.board.append(ineligible)
        selected = self.game.create_minion("EXAMPLE_TRIPLE")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        selected.set_tag(GameTag.TECH_LEVEL, 3)
        self.player.board.append(selected)
        self.game._auto_resolve_choices = False

        script = CARDS.get("TB_BaconShop_HP_075").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertNotIn(ineligible, candidates)
        self.assertIn(selected, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertIn(ineligible, self.player.board)
        self.assertNotIn(selected, self.player.board)
        self.assertEqual(selected.zone, Zone.GRAVEYARD)
        self.assertTrue(selected.dead)
        self.assertIn(selected, self.player.graveyard)
        self.assertIsNotNone(self.game._pending_choice)
        for card_id, _name in self.game._pending_choice.options:
            tier = self.game.card_db.get(card_id).tech_level
            self.assertGreaterEqual(tier, 1)
            self.assertLessEqual(tier, 2)


class TestMutanusSell(CurrentHeroPowerGapTestCase):
    def test_mutanus_targets_selected_friendly_to_sell_and_buffs_random_other(self):
        selected = self.game.create_minion("EXAMPLE_TRIPLE")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        selected.set_tag(GameTag.BASE_ATK, 8)
        selected.set_tag(GameTag.BASE_HEALTH, 9)
        selected.set_tag(GameTag.HEALTH, 9)
        self.player.board.append(selected)
        receiver = self.game.create_minion("EXAMPLE_VANILLA")
        receiver.controller = self.player
        receiver.zone = Zone.PLAY
        self.player.board.append(receiver)
        receiver_atk = receiver.atk
        receiver_health = receiver.max_health
        selected_atk = selected.atk
        selected_health = selected.max_health

        script = CARDS.get("BG20_HERO_301p").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(selected, candidates)
        self.assertIn(receiver, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertNotIn(selected, self.player.board)
        self.assertEqual(selected.zone, Zone.GRAVEYARD)
        self.assertTrue(selected.dead)
        self.assertIn(selected, self.player.graveyard)
        self.assertEqual(receiver.atk, receiver_atk + selected_atk)
        self.assertEqual(receiver.max_health, receiver_health + selected_health)
        self.assertEqual(self.player.gold, 1)


class TestRenoGolden(CurrentHeroPowerGapTestCase):
    def test_reno_make_golden_targets_selected_non_golden_friendly(self):
        selected = self.game.create_minion("EXAMPLE_VANILLA")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        selected.set_tag(GameTag.BASE_ATK, 3)
        selected.set_tag(GameTag.BASE_HEALTH, 4)
        selected.set_tag(GameTag.HEALTH, 4)
        self.player.board.append(selected)
        other = self.game.create_minion("EXAMPLE_TRIPLE")
        other.controller = self.player
        other.zone = Zone.PLAY
        other.set_tag(GameTag.BASE_ATK, 8)
        other.set_tag(GameTag.BASE_HEALTH, 9)
        other.set_tag(GameTag.HEALTH, 9)
        self.player.board.append(other)

        script = CARDS.get("TB_BaconShop_HP_046").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(selected, candidates)
        self.assertIn(other, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertTrue(selected.is_golden)
        self.assertEqual(selected.atk, 6)
        self.assertEqual(selected.max_health, 8)
        self.assertEqual(selected.health, 8)
        self.assertFalse(other.is_golden)
        self.assertEqual(other.atk, 8)
        self.assertEqual(other.max_health, 9)
        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER_COST), 999)


class TestMalygosTavernReplacement(CurrentHeroPowerGapTestCase):
    def test_malygos_targets_selected_tavern_minion_and_keeps_same_tier_slot(self):
        tavern_ids = self.game.minion_pool.draw(2, count=2, min_tier=2)
        self.assertEqual(len(tavern_ids), 2)
        for card_id in tavern_ids:
            minion = self.game.create_minion(card_id)
            minion.controller = self.player
            minion.zone = Zone.TAVERN
            self.player.tavern.append(minion)
        selected = self.player.tavern[0]
        other_tavern = self.player.tavern[1]
        selected_tier = selected.tech_level
        board_minion = self.game.create_minion("EXAMPLE_VANILLA")
        board_minion.controller = self.player
        board_minion.zone = Zone.PLAY
        self.player.board.append(board_minion)
        board_card_id = board_minion.get_tag(GameTag.CARD_ID)

        script = CARDS.get("TB_BaconShop_HP_052").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        self.assertEqual(self.game.get_pending_target_domain(), "tavern")
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(selected, candidates)
        self.assertIn(other_tavern, candidates)
        self.assertNotIn(board_minion, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertEqual(len(self.player.tavern), 2)
        replacement = self.player.tavern[0]
        self.assertIsNot(replacement, selected)
        self.assertIs(self.player.tavern[1], other_tavern)
        self.assertEqual(replacement.tech_level, selected_tier)
        self.assertIs(replacement.controller, self.player)
        self.assertEqual(replacement.zone, Zone.TAVERN)
        self.assertEqual(selected.zone, Zone.REMOVED)
        self.assertFalse(selected.dead)
        self.assertIn(board_minion, self.player.board)
        self.assertEqual(board_minion.get_tag(GameTag.CARD_ID), board_card_id)


class TestGeorgeBoonOfLight(CurrentHeroPowerGapTestCase):
    def test_boon_of_light_targets_selected_friendly_without_divine_shield(self):
        selected = self.game.create_minion("EXAMPLE_VANILLA")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        self.player.board.append(selected)
        other = self.game.create_minion("EXAMPLE_TRIPLE")
        other.controller = self.player
        other.zone = Zone.PLAY
        self.player.board.append(other)
        already_shielded = self.game.create_minion("EXAMPLE_VANILLA")
        already_shielded.controller = self.player
        already_shielded.zone = Zone.PLAY
        already_shielded.set_tag(GameTag.DIVINE_SHIELD, True)
        self.player.board.append(already_shielded)

        script = CARDS.get("TB_BaconShop_HP_010").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(selected, candidates)
        self.assertIn(other, candidates)
        self.assertNotIn(already_shielded, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertTrue(selected.divine_shield)
        self.assertFalse(other.divine_shield)
        self.assertTrue(already_shielded.divine_shield)


class TestMillificentTinker(CurrentHeroPowerGapTestCase):
    def test_tinker_unlocks_at_tier_four_and_discovers_magnetic_mech(self):
        script = CARDS.get("TB_BaconShop_HP_015").scripts

        self.player.tavern_tier = 3
        self.assertIsNone(script.hero_power(self.player, self.game))

        self.player.tavern_tier = 4
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.game._auto_resolve_choices = False
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertEqual(choice.choice_type, "minion")
        self.assertGreater(len(choice.options), 0)
        for card_id, _name in choice.options:
            data = self.game.card_db.get(card_id)
            self.assertEqual(data.cardtype, CardType.MINION)
            self.assertIn(data.race, (Race.MECH, Race.ALL))
            self.assertGreater(data.tech_level, 0)
            self.assertTrue(data.tags.get(GameTag.MAGNETIC, False))
            self.assertFalse(card_id.startswith("EXAMPLE"))


class TestAlexstraszaQueenOfDragons(CurrentHeroPowerGapTestCase):
    def test_queen_of_dragons_unlocks_at_tier_four_and_discovers_dragon(self):
        script = CARDS.get("TB_BaconShop_HP_064").scripts

        self.player.tavern_tier = 3
        self.assertIsNone(script.hero_power(self.player, self.game))

        self.player.tavern_tier = 4
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.game._auto_resolve_choices = False
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertEqual(choice.choice_type, "minion")
        self.assertGreater(len(choice.options), 0)
        for card_id, _name in choice.options:
            data = self.game.card_db.get(card_id)
            self.assertEqual(data.cardtype, CardType.MINION)
            self.assertEqual(data.race, Race.DRAGON)
            self.assertGreater(data.tech_level, 0)
            self.assertLessEqual(data.tech_level, self.player.tavern_tier)
            self.assertFalse(card_id.startswith("EXAMPLE"))


class TestShudderwockBattlecryTarget(CurrentHeroPowerGapTestCase):
    def test_shudderwock_targets_selected_friendly_battlecry_minion(self):
        first = self.game.create_minion("EXAMPLE_BATTLECRY")
        first.controller = self.player
        first.zone = Zone.PLAY
        self.player.board.append(first)
        second = self.game.create_minion("EXAMPLE_BATTLECRY")
        second.controller = self.player
        second.zone = Zone.PLAY
        self.player.board.append(second)
        vanilla = self.game.create_minion("EXAMPLE_VANILLA")
        vanilla.controller = self.player
        vanilla.zone = Zone.PLAY
        self.player.board.append(vanilla)
        first_atk, first_health = first.atk, first.max_health
        second_atk, second_health = second.atk, second.max_health
        vanilla_atk, vanilla_health = vanilla.atk, vanilla.max_health

        script = CARDS.get("TB_BaconShop_HP_022").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(first, candidates)
        self.assertIn(second, candidates)
        self.assertNotIn(vanilla, candidates)

        self.game.resolve_pending_target(candidates.index(second))

        self.assertEqual(first.atk, first_atk)
        self.assertEqual(first.max_health, first_health)
        self.assertEqual(second.atk, second_atk + 2)
        self.assertEqual(second.max_health, second_health + 2)
        self.assertEqual(vanilla.atk, vanilla_atk)
        self.assertEqual(vanilla.max_health, vanilla_health)


class TestZerekCloningGallery(CurrentHeroPowerGapTestCase):
    def test_zerek_targets_selected_friendly_and_summons_exact_copy(self):
        unselected = self.game.create_minion("EXAMPLE_TRIPLE")
        unselected.controller = self.player
        unselected.zone = Zone.PLAY
        self.player.board.append(unselected)
        selected = self.game.create_minion("EXAMPLE_VANILLA")
        selected.controller = self.player
        selected.zone = Zone.PLAY
        selected.set_tag(GameTag.TAUNT, True)
        selected.add_buff(BuffEnchantment(atk=3, health=4))
        self.player.board.append(selected)
        selected_health = selected.health

        script = CARDS.get("BG31_HERO_005p").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.assertIn(unselected, candidates)
        self.assertIn(selected, candidates)

        self.game.resolve_pending_target(candidates.index(selected))

        self.assertEqual(len(self.player.board), 3)
        clone = self.player.board[-1]
        self.assertIsNot(clone, selected)
        self.assertEqual(clone.get_tag(GameTag.CARD_ID), selected.get_tag(GameTag.CARD_ID))
        self.assertEqual(clone.atk, selected.atk)
        self.assertEqual(clone.max_health, selected.max_health)
        self.assertEqual(clone.health, selected_health)
        self.assertTrue(clone.taunt)
        self.assertEqual(len(clone._buffs), len(selected._buffs))
        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER_COST), 999)
        self.assertIs(self.player.board[0], unselected)
        self.assertIs(self.player.board[1], selected)


class TestCookieStirThePot(CurrentHeroPowerGapTestCase):
    def test_cookie_targets_selected_minions_and_discovers_from_gathered_types(self):
        beast = self.game.create_minion("EXAMPLE_VANILLA")
        beast.controller = self.player
        beast.zone = Zone.PLAY
        self.player.board.append(beast)
        mech = self.game.create_minion("EXAMPLE_DIVINE_SHIELD")
        mech.controller = self.player
        mech.zone = Zone.PLAY
        self.player.board.append(mech)
        murloc = self.game.create_minion("EXAMPLE_BATTLECRY")
        murloc.controller = self.player
        murloc.zone = Zone.PLAY
        self.player.board.append(murloc)
        script = CARDS.get("BG21_HERO_020p").scripts

        def use_cookie_on(target):
            action = script.hero_power(self.player, self.game)
            self.assertIsNotNone(action)
            self.assertFalse(isinstance(action, (list, tuple)))
            self.game.queue_action(action, source=self.player)
            self.game.resolve_queue()
            self.assertTrue(self.game.has_pending_target())
            candidates = self.game.get_pending_target_candidates()
            self.assertIn(target, candidates)
            self.game.resolve_pending_target(candidates.index(target))

        use_cookie_on(beast)
        self.assertNotIn(beast, self.player.board)
        self.assertIn(beast, self.player.graveyard)
        self.assertEqual(self.player.get_tag(GameTag.IMPROVE_COUNTER), 1)
        self.assertEqual(set(self.player._cookie_pot_races), {Race.BEAST})

        use_cookie_on(mech)
        self.assertNotIn(mech, self.player.board)
        self.assertIn(mech, self.player.graveyard)
        self.assertEqual(self.player.get_tag(GameTag.IMPROVE_COUNTER), 2)
        self.assertEqual(set(self.player._cookie_pot_races), {Race.BEAST, Race.MECH})

        self.game._auto_resolve_choices = False
        use_cookie_on(murloc)
        self.assertNotIn(murloc, self.player.board)
        self.assertIn(murloc, self.player.graveyard)
        self.assertEqual(self.player.get_tag(GameTag.IMPROVE_COUNTER), 0)
        self.assertEqual(getattr(self.player, "_cookie_pot_races", []), [])
        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        allowed_races = {Race.BEAST, Race.MECH, Race.MURLOC}
        self.assertGreater(len(choice.options), 0)
        for card_id, _name in choice.options:
            data = self.game.card_db.get(card_id)
            self.assertIn(data.race, allowed_races)


class TestNobundoHandReplacement(CurrentHeroPowerGapTestCase):
    def test_nobundo_replaces_hand_without_death_or_graveyard(self):
        old_cards = []
        for _ in range(2):
            card = self.game.create_minion("EXAMPLE_VANILLA")
            card.controller = self.player
            card.zone = Zone.HAND
            self.player.hand.append(card)
            old_cards.append(card)
        script = CARDS.get("BG31_HERO_003p").scripts

        result = script.hero_power(self.player, self.game)

        self.assertEqual(self.player.hand, [])
        for card in old_cards:
            self.assertEqual(card.zone, Zone.REMOVED)
            self.assertFalse(card.dead)
            self.assertNotIn(card, self.player.graveyard)

        self._queue_result(result)
        self.assertEqual(len(self.player.hand), len(old_cards))


class TestSpiritSwapAndMatchFixing(CurrentHeroPowerGapTestCase):
    def test_voljin_attack_swap_uses_two_selected_friendly_minions(self):
        low = self.game.create_minion("EXAMPLE_VANILLA")
        low.controller = self.player
        low.zone = Zone.PLAY
        self.player.board.append(low)
        middle = self.game.create_minion("EXAMPLE_VANILLA")
        middle.controller = self.player
        middle.zone = Zone.PLAY
        middle.set_tag(GameTag.BASE_ATK, 5)
        self.player.board.append(middle)
        high = self.game.create_minion("EXAMPLE_VANILLA")
        high.controller = self.player
        high.zone = Zone.PLAY
        high.set_tag(GameTag.BASE_ATK, 9)
        self.player.board.append(high)

        script = CARDS.get("BG20_HERO_201p").scripts
        action = script.hero_power(self.player, self.game)
        self.assertIsNotNone(action)
        self.assertFalse(isinstance(action, (list, tuple)))
        self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        first_candidates = self.game.get_pending_target_candidates()
        self.assertIn(low, first_candidates)
        self.assertIn(middle, first_candidates)
        self.assertIn(high, first_candidates)

        self.game.resolve_pending_target(first_candidates.index(low))

        self.assertTrue(self.game.has_pending_target())
        second_candidates = self.game.get_pending_target_candidates()
        self.assertNotIn(low, second_candidates)
        self.assertIn(middle, second_candidates)
        self.assertIn(high, second_candidates)

        self.game.resolve_pending_target(second_candidates.index(high))

        self.assertEqual(low.atk, 9)
        self.assertEqual(middle.atk, 5)
        self.assertEqual(high.atk, 2)

    def test_spirit_swap_gives_two_friendly_minions_each_others_attack(self):
        first = self.game.create_minion("EXAMPLE_VANILLA")
        first.controller = self.player
        first.zone = Zone.PLAY
        self.player.board.append(first)
        second = self.game.create_minion("EXAMPLE_VANILLA")
        second.controller = self.player
        second.zone = Zone.PLAY
        second.set_tag(GameTag.BASE_ATK, 5)
        self.player.board.append(second)

        script = CARDS.get("BG20_HERO_201p2").scripts
        self.game.queue_action(script.hero_power(self.player, self.game), source=self.player)
        self.game.resolve_queue()
        self.game.resolve_pending_target(0)
        self.game.resolve_queue()

        self.assertEqual(first.atk, 7)
        self.assertEqual(second.atk, 7)

    def test_match_fixing_records_and_resolves_next_combat_prediction(self):
        friendly = self.game.create_minion("EXAMPLE_VANILLA")
        friendly.controller = self.player
        friendly.zone = Zone.PLAY
        friendly.set_tag(GameTag.BASE_ATK, 10)
        self.player.board.append(friendly)
        enemy = self.game.create_minion("EXAMPLE_VANILLA")
        enemy.controller = self.opponent
        enemy.zone = Zone.PLAY
        self.opponent.board.append(enemy)

        script = CARDS.get("BG27_Anomaly_805t").scripts
        script.on_summon(self.player, self.game)
        action = script.hero_power(self.player, self.game)
        if action is not None:
            self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertEqual(self.player._match_fixing_guess_id, id(self.player))

        self.game._last_combat_winner = self.player
        self.game.broadcast("COMBAT_END", self.game.turn)
        self.game.resolve_queue()

        self.assertIsNone(self.player._match_fixing_guess_id)


class TestAnomalyHeroPowerItems(CurrentHeroPowerGapTestCase):
    def test_mystery_cube_replaces_its_lesser_trinket_each_turn_from_turn_five(self):
        script = CARDS.get("BG35_Anomaly_002t").scripts
        script.on_summon(self.player, self.game)

        self.game.turn = 5
        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.trinkets), 1)
        first = self.player.trinkets[0]
        self.assertFalse(first.get_tag(GameTag.CARD_ID).endswith("t"))

        self.game.turn = 6
        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.trinkets), 1)
        self.assertNotIn(first, self.player.trinkets)

    def test_lesser_crystal_ball_copies_bought_lesser_trinket_and_clears_power(self):
        self.player.set_tag(GameTag.SECONDARY_HERO_POWER_ID, "BG35_Anomaly_007t")
        script = CARDS.get("BG35_Anomaly_007t").scripts
        script.on_summon(self.player, self.game)

        self.game.broadcast("TRINKET_PURCHASED", self.player, "BG35_MagicItem_814")
        self.game.resolve_queue()

        self.assertTrue(any(t.get_tag(GameTag.CARD_ID) == "BG35_MagicItem_814" for t in self.player.trinkets))
        self.assertEqual(self.player.get_tag(GameTag.SECONDARY_HERO_POWER_ID), 0)

    def test_greater_crystal_ball_copies_bought_greater_trinket_and_clears_power(self):
        self.player.set_tag(GameTag.SECONDARY_HERO_POWER_ID, "BG35_Anomaly_008t")
        script = CARDS.get("BG35_Anomaly_008t").scripts
        script.on_summon(self.player, self.game)

        self.game.broadcast("TRINKET_PURCHASED", self.player, "BG35_MagicItem_803t")
        self.game.resolve_queue()

        self.assertTrue(any(t.get_tag(GameTag.CARD_ID) == "BG35_MagicItem_803t" for t in self.player.trinkets))
        self.assertEqual(self.player.get_tag(GameTag.SECONDARY_HERO_POWER_ID), 0)


class TestCurrentHeroSummonReferences(CurrentHeroPowerGapTestCase):
    def _hero_power_source(self, hero_power_id):
        class Source:
            pass

        source = Source()
        source.controller = self.player
        source.data = CARDS.get(hero_power_id)
        return source

    def test_start_with_minion_hero_powers_use_current_token_ids(self):
        cases = [
            ("TB_BaconShop_HP_105", "TB_BaconShop_HP_105t"),
            ("BG21_HERO_030p", "BG21_HERO_030t"),
        ]
        for hero_power_id, expected_card_id in cases:
            with self.subTest(hero_power_id=hero_power_id):
                self.player.board.clear()
                source = self._hero_power_source(hero_power_id)
                script = source.data.scripts
                self._queue_result(script.on_summon(source, self.game), source=source)
                self.assertEqual(self.player.board[0].get_tag(GameTag.CARD_ID), expected_card_id)

    def test_onyxia_avenge_summons_current_onyxian_whelp(self):
        script = CARDS.get("BG22_HERO_305p").scripts
        script.on_summon(self.player, self.game)

        trigger = self.game.create_minion("EXAMPLE_VANILLA")
        trigger.controller = self.player
        self.game.broadcast(AVENGE_TRIGGER, trigger)
        self.game.resolve_queue()

        self.assertEqual(self.player.board[0].get_tag(GameTag.CARD_ID), "BG22_HERO_305t")

    def test_legacy_kerrigan_zerg_script_uses_current_zergling_token(self):
        from hsrl.cards.heroes.scripts import KerriganZergScript

        KerriganZergScript.on_summon(self.player, self.game)
        self.game.broadcast(TURN_BEGIN, self.player)
        self.game.resolve_queue()

        self.assertEqual(self.player.board[0].get_tag(GameTag.CARD_ID), "BG31_HERO_811t2")


class TestKerriganZergMorphs(CurrentHeroPowerGapTestCase):
    def test_kerrigan_starts_with_larva_and_can_unlock_zerg_morphs(self):
        script = CARDS.get("BG31_HERO_811p").scripts
        script.on_summon(self.player, self.game)
        self.game.resolve_queue()

        self.assertEqual(self.player.board[0].get_tag(GameTag.CARD_ID), "BG31_HERO_811t")

        action = script.hero_power(self.player, self.game)
        if action is not None:
            self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertEqual(self.player.get_tag(GameTag.ZERG_MORPH_TIER), 2)

    def test_evolution_chamber_morphs_larva_into_unlocked_zerg(self):
        ensure_bg_card_registered(self.game, "BG31_HERO_811t")
        larva = self.game.create_minion("BG31_HERO_811t")
        larva.controller = self.player
        larva.zone = Zone.PLAY
        self.player.board.append(larva)
        script = CARDS.get("BG31_HERO_811p2").scripts
        script.on_summon(self.player, self.game)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertIn(
            self.player.board[0].get_tag(GameTag.CARD_ID),
            {
                "BG31_HERO_811t2",
                "BG31_HERO_811t3",
                "BG31_HERO_811t4",
                "BG31_HERO_811t5",
                "BG31_HERO_811t6",
                "BG31_HERO_811t7",
            },
        )

        action = script.hero_power(self.player, self.game)
        if action is not None:
            self.game.queue_action(action, source=self.player)
        self.game.resolve_queue()

        self.assertEqual(self.player.get_tag(GameTag.ZERG_MORPH_TIER), 3)

    def test_zerg_morph_uses_transform_zone_and_position_semantics(self):
        ensure_bg_card_registered(self.game, "BG31_HERO_811t")
        larva = self.game.create_minion("BG31_HERO_811t")
        right = self.game.create_minion("EXAMPLE_VANILLA")
        self.game.summon(self.player, larva)
        self.game.summon(self.player, right)
        script = CARDS.get("BG31_HERO_811p2").scripts
        script.on_summon(self.player, self.game)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        morphed = self.player.board[0]
        self.assertIsNot(morphed, larva)
        self.assertIs(morphed.controller, self.player)
        self.assertEqual(morphed.zone, Zone.PLAY)
        self.assertEqual(larva.zone, Zone.REMOVED)
        self.assertFalse(larva.dead)
        self.assertNotIn(larva, self.player.graveyard)
        self.assertEqual([m.zone_position for m in self.player.board], [0, 1])


class TestTessBobsBurgles(CurrentHeroPowerGapTestCase):
    def test_bobs_burgles_refreshes_tavern_with_plain_last_opponent_warband_copies(self):
        old_tavern_minion = self.game.create_minion("EXAMPLE_VANILLA")
        old_tavern_minion.controller = self.player
        old_tavern_minion.zone = Zone.TAVERN
        self.player.tavern.append(old_tavern_minion)

        opponent_minion = self.game.create_minion("EXAMPLE_TIER2")
        opponent_minion.controller = self.opponent
        opponent_minion.zone = Zone.PLAY
        base_atk = opponent_minion.atk
        base_health = opponent_minion.health
        opponent_minion.add_buff(BuffEnchantment(atk=20, health=20))
        opponent_minion.set_tag(GameTag.HEALTH, opponent_minion.max_health)
        self.player.last_opponent_board = [opponent_minion]

        self._run_hero_power("TB_BaconShop_HP_077")

        self.assertEqual(len(self.player.tavern), 1)
        copied = self.player.tavern[0]
        self.assertIsNot(copied, opponent_minion)
        self.assertIs(copied.controller, self.player)
        self.assertEqual(copied.zone, Zone.TAVERN)
        self.assertEqual(copied.get_tag(GameTag.CARD_ID), "EXAMPLE_TIER2")
        self.assertEqual(copied.atk, base_atk)
        self.assertEqual(copied.health, base_health)


class TestLohHeroicInspiration(CurrentHeroPowerGapTestCase):
    def test_heroic_inspiration_is_passive_and_rewards_after_fifteen_friendly_attacks(self):
        self.player.tavern_tier = 4
        self.game._auto_resolve_choices = False
        script = CARDS.get("BG33_HERO_001p_ALT").scripts

        self.assertIsNone(script.hero_power(self.player, self.game))
        script.on_summon(self.player, self.game)

        attacker = self.game.create_minion("EXAMPLE_VANILLA")
        self.game.summon(self.player, attacker)

        for _ in range(14):
            self.game.broadcast(AFTER_ATTACK, attacker, self.opponent)
            self.game.resolve_queue()

        self.assertIsNone(self.game._pending_choice)

        self.game.broadcast(AFTER_ATTACK, attacker, self.opponent)
        self.game.resolve_queue()

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertEqual(choice.choice_type, "minion")
        offered_tiers = [
            CARDS.get(card_id).tech_level
            for card_id, _ in choice.options
        ]
        self.assertTrue(offered_tiers)
        self.assertTrue(all(1 <= tier <= 5 for tier in offered_tiers))


class TestGallywixSmartSavings(CurrentHeroPowerGapTestCase):
    def test_smart_savings_saves_sold_minion_gold_for_next_turn(self):
        script = CARDS.get("TB_BaconShop_HP_008").scripts

        self.assertIsNone(script.hero_power(self.player, self.game))
        script.on_summon(self.player, self.game)
        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER_COST), 0)

        sold = self.game.create_minion("EXAMPLE_VANILLA")
        self.game.summon(self.player, sold)
        self.player.gold = 0

        self.game.sell_minion(self.player, sold)

        self.assertEqual(self.player.gold, 1)
        self.assertEqual(self.player.get_tag("SMART_SAVINGS_SAVED_GOLD"), 1)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(self.player.gold, 2)
        self.assertEqual(self.player.get_tag("SMART_SAVINGS_SAVED_GOLD", 0), 0)


class TestVashjRelicsOfTheDeep(CurrentHeroPowerGapTestCase):
    def test_relics_of_the_deep_gets_random_spellcraft_spell_at_turn_start(self):
        script = CARDS.get("BG23_HERO_304p").scripts

        self.assertIsNone(script.hero_power(self.player, self.game))
        script.on_summon(self.player, self.game)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(len(self.player.hand), 1)
        spell = self.player.hand[0]
        self.assertEqual(spell.get_tag(GameTag.CARDTYPE), CardType.SPELL)
        self.assertTrue(spell.get_tag(GameTag.SPELLCRAFT_SPELL))


class TestJaraxxusBloodfury(CurrentHeroPowerGapTestCase):
    def test_bloodfury_opens_nether_portal_after_friendly_minions_deal_150_damage(self):
        jaraxxus = Player(CARDS.get("TB_BaconShop_HERO_37"), game=self.game)
        jaraxxus.health = 40
        self.game.players = [jaraxxus, self.opponent]

        script = CARDS.get("TB_BaconShop_HP_036").scripts
        self.assertIsNone(script.hero_power(jaraxxus, self.game))
        script.on_summon(jaraxxus, self.game)

        attacker = self.game.create_minion("EXAMPLE_VANILLA")
        attacker.controller = jaraxxus
        defender = self.game.create_minion("EXAMPLE_VANILLA")
        defender.controller = self.opponent
        defender.add_buff(BuffEnchantment(health=200))
        defender.set_tag(GameTag.HEALTH, defender.max_health)

        self.game.queue_action(Hit(defender, 149, source=attacker), source=attacker)
        self.game.resolve_queue()
        self.assertEqual(jaraxxus.get_tag("BLOODFURY_DAMAGE_LEFT"), 1)
        self.assertEqual(jaraxxus.get_tag(GameTag.HERO_POWER), "TB_BaconShop_HP_036")

        self.game.queue_action(Hit(defender, 1, source=attacker), source=attacker)
        self.game.resolve_queue()

        self.assertTrue(jaraxxus.get_tag("BLOODFURY_PORTAL_OPEN"))
        self.assertEqual(jaraxxus.get_tag(GameTag.HERO_POWER), "TB_BaconShop_HP_036t")
        self.assertIs(jaraxxus.data.scripts, CARDS.get("TB_BaconShop_HP_036t").scripts)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        self.assertEqual(len(jaraxxus.hand), 2)
        self.assertTrue(all(card.race == Race.DEMON for card in jaraxxus.hand))


class TestNguyenPowerOfTheStorm(CurrentHeroPowerGapTestCase):
    def test_power_of_the_storm_offers_two_new_hero_powers_at_turn_start(self):
        self.game._auto_resolve_choices = False
        self.player.set_tag(GameTag.HERO_POWER, "BG20_HERO_202p")
        script = CARDS.get("BG20_HERO_202p").scripts

        self.assertIsNone(script.hero_power(self.player, self.game))
        script.on_summon(self.player, self.game)
        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER_COST), 0)

        self.game.broadcast(TURN_BEGIN, self.game.turn)
        self.game.resolve_queue()

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertEqual(choice.choice_type, "discover_hero_power")
        self.assertEqual(len(choice.options), 2)
        offered_ids = [card_id for card_id, _ in choice.options]
        self.assertNotIn("BG20_HERO_202p", offered_ids)
        self.assertTrue(all(CARDS.get(card_id).cardtype == CardType.HERO_POWER
                            for card_id in offered_ids))

        chosen_id = choice.options[0][0]
        self.game.resolve_pending_choice(0)

        self.assertEqual(self.player.get_tag(GameTag.HERO_POWER), chosen_id)
        self.assertIs(self.player.data.scripts, CARDS.get(chosen_id).scripts)


if __name__ == "__main__":
    unittest.main()
