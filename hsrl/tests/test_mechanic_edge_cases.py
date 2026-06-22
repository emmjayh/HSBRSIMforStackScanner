"""Regression tests for high-risk compound mechanic interactions."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.anomalies  # noqa: F401 - register anomaly scripts
import hsrl.cards.heroes  # noqa: F401 - register hero scripts
import hsrl.cards.minions  # noqa: F401 - register example cards
import hsrl.cards.rewards  # noqa: F401 - register quest/reward cards
import hsrl.cards.spells  # noqa: F401 - register spell cards
import hsrl.cards.trinkets  # noqa: F401 - register trinkets
from hsrl.core.actions import (
    AddToHand,
    Action,
    Attack,
    AttackImmediately,
    AvengeIncrement,
    ChooseOne,
    DiscoverMinion,
    DiscoverSpell,
    Buff,
    CastGeneratedTavernSpell,
    CastRandomGeneratedTavernSpell,
    CastSpellOnTarget,
    CastTavernSpell,
    CloneMinion,
    DealDamageToRandomEnemy,
    Destroy,
    FodderConsume,
    Hit,
    MAX_HAND_SIZE,
    PendingChoice,
    PlayMinion,
    RemoveMinion,
    Silence,
    Simultaneous,
    SpendGold,
    Summon,
    TargetedAction,
    Transform,
    TriggerBattlecry,
    UpgradeTavern,
    UseHeroPower,
)
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Race, Step, Zone
from hsrl.core.events import EventListener
from hsrl.core.game import Game
from hsrl.core.minion_pool import MinionPool
from hsrl.core.player import Player


class MechanicEdgeCaseTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=7)
        self.game.card_db = CARDS
        self.game.minion_pool = MinionPool(CARDS)
        self.p1 = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.p2 = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players = [self.p1, self.p2]

    def _minion(self, card_id="EXAMPLE_VANILLA", player=None, atk=None, health=None):
        minion = self.game.create_minion(card_id)
        if atk is not None:
            minion.set_tag(GameTag.BASE_ATK, atk)
        if health is not None:
            minion.set_tag(GameTag.BASE_HEALTH, health)
            minion.set_tag(GameTag.HEALTH, health)
        if player is not None:
            self.game.summon(player, minion)
        return minion

    def _fill_hand(self, player):
        while len(player.hand) < MAX_HAND_SIZE:
            filler = self.game.create_minion("EXAMPLE_VANILLA")
            filler.controller = player
            filler.zone = Zone.HAND
            player.hand.append(filler)

    def _equip_trinket(self, card_id):
        trinket = self.game.card_db.create_trinket(card_id, game=self.game)
        trinket.controller = self.p1
        self.p1.trinkets.append(trinket)
        return trinket


class TestTargetabilityAndDamage(MechanicEdgeCaseTestCase):
    def test_random_damage_skips_stealth_immune_and_untargetable_minions(self):
        legal = self._minion(player=self.p2, health=20)
        stealth = self._minion(player=self.p2, health=20)
        immune = self._minion(player=self.p2, health=20)
        untargetable = self._minion(player=self.p2, health=20)
        stealth.set_tag(GameTag.STEALTH, True)
        immune.set_tag(GameTag.IMMUNE, True)
        untargetable.set_tag(GameTag.UNTARGETABLE, True)

        self.game.queue_action(DealDamageToRandomEnemy(self.p1, 1, count=5))
        self.game.resolve_queue()

        self.assertEqual(legal.health, 15)
        self.assertEqual(stealth.health, 20)
        self.assertEqual(immune.health, 20)
        self.assertEqual(untargetable.health, 20)

    def test_random_damage_resolves_before_prequeued_sibling_actions(self):
        target = self._minion(player=self.p2, health=1)

        self.game.queue_action(DealDamageToRandomEnemy(self.p1, 1))
        self.game.queue_action(Buff(target, health=10))
        self.game.resolve_queue()

        self.assertTrue(target.dead)
        self.assertEqual(target.max_health, 1)
        self.assertNotIn(target, self.p2.board)

    def test_immediate_attack_ignores_stealthed_taunt(self):
        attacker = self._minion(player=self.p1, atk=3, health=10)
        stealthed_taunt = self._minion("EXAMPLE_TAUNT", player=self.p2, health=10)
        normal = self._minion(player=self.p2, health=10)
        stealthed_taunt.set_tag(GameTag.STEALTH, True)
        self.game.step = Step.COMBAT
        self.game._current_combat_opponents[self.p1] = self.p2

        self.game.queue_action(AttackImmediately(attacker))
        self.game.resolve_queue()

        self.assertEqual(stealthed_taunt.health, 10)
        self.assertEqual(normal.health, 7)

    def test_immediate_attack_resolves_before_prequeued_sibling_actions(self):
        attacker = self._minion(player=self.p1, atk=3, health=10)
        defender = self._minion(player=self.p2, atk=0, health=3)

        self.game.queue_action(AttackImmediately(attacker))
        self.game.queue_action(Buff(defender, health=10))
        self.game.resolve_queue()

        self.assertTrue(defender.dead)
        self.assertEqual(defender.max_health, 3)
        self.assertNotIn(defender, self.p2.board)

    def test_immune_minion_takes_no_direct_hit_damage(self):
        target = self._minion(player=self.p2, health=10)
        target.set_tag(GameTag.IMMUNE, True)

        self.game.queue_action(Hit(target, 4))
        self.game.resolve_queue()

        self.assertEqual(target.health, 10)
        self.assertFalse(target.dead)

    def test_attack_damage_resolves_before_prequeued_sibling_actions(self):
        attacker = self._minion(player=self.p1, atk=3, health=10)
        defender = self._minion(player=self.p2, atk=0, health=3)

        self.game.queue_action(Attack(attacker, defender))
        self.game.queue_action(Buff(defender, health=10))
        self.game.resolve_queue()

        self.assertTrue(defender.dead)
        self.assertEqual(defender.max_health, 3)
        self.assertNotIn(defender, self.p2.board)

    def test_die_after_attack_resolves_before_prequeued_sibling_actions(self):
        attacker = self._minion(player=self.p1, atk=3, health=10)
        defender = self._minion(player=self.p2, atk=0, health=10)
        self.p1.set_tag(GameTag.DIE_AFTER_ATTACK, True)

        self.game.queue_action(Attack(attacker, defender))
        self.game.queue_action(Buff(attacker, health=10))
        self.game.resolve_queue()

        self.assertTrue(attacker.dead)
        self.assertEqual(attacker.max_health, 10)
        self.assertNotIn(attacker, self.p1.board)

    def test_deferred_targeted_action_revalidates_target_before_resolving(self):
        legal = self._minion(player=self.p1, health=10)
        stale = self._minion(player=self.p1, health=10)

        action = TargetedAction(
            lambda: [m for m in self.p1.board if not m.dead],
            lambda target: Buff(target, atk=5, health=5),
            label="stale target regression",
        )
        action.target = stale
        self.game.queue_action(RemoveMinion(stale, Zone.REMOVED), source=stale)
        self.game.queue_action(action)
        self.game.resolve_queue()

        self.assertEqual(legal.atk, 2)
        self.assertEqual(legal.max_health, 10)
        self.assertEqual(stale.zone, Zone.REMOVED)
        self.assertEqual(stale.atk, 2)
        self.assertEqual(stale.max_health, 10)

    def test_pending_target_survives_extra_queue_resolution(self):
        target = self._minion(player=self.p1, health=10)
        action = TargetedAction(
            lambda: [m for m in self.p1.board if not m.dead],
            lambda selected: Buff(selected, atk=5, health=5),
            label="pending target regression",
        )

        self.game.queue_action(action)
        self.game.resolve_queue()
        self.assertTrue(self.game.has_pending_target())

        self.game.resolve_queue()
        self.assertTrue(self.game.has_pending_target())

        self.game.resolve_pending_target(0)

        self.assertEqual(target.atk, 7)
        self.assertEqual(target.max_health, 15)

    def test_snapshot_restore_rewinds_queued_targeted_action_state(self):
        first = self._minion(player=self.p1, health=10)
        second = self._minion(player=self.p1, health=10)
        action = TargetedAction(
            lambda: [m for m in self.p1.board if not m.dead],
            lambda selected: Buff(selected, atk=5, health=5),
            label="queued target rollback regression",
        )

        self.game.queue_action(action)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.resolve_queue()
        self.assertTrue(self.game.has_pending_target())
        self.game.resolve_pending_target(1)
        self.assertEqual(second.atk, 7)

        self.game.restore_player_state(self.p1, snapshot)

        self.assertIsNone(action.target)
        self.game.resolve_queue()

        self.assertTrue(self.game.has_pending_target())
        self.assertEqual(first.atk, 2)
        self.assertEqual(second.atk, 2)

    def test_snapshot_restore_rewinds_queued_action_internal_state(self):
        original = self._minion(player=self.p1, health=10)
        action = CloneMinion(original)
        self.game.queue_action(action)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.resolve_queue()
        self.assertIsNotNone(action.clone)

        self.game.restore_player_state(self.p1, snapshot)

        self.assertIsNone(action.clone)
        self.assertEqual(self.game._action_queue[0][0], action)


class TestPlayVersusSummonEvents(MechanicEdgeCaseTestCase):
    def _capture_events(self):
        captured = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            captured.append(name)
            return original_broadcast(name, *args)

        self.game.broadcast = capture
        return captured

    def test_direct_summon_does_not_fire_play_events(self):
        minion = self._minion()
        minion.set_tag(GameTag.RACE, Race.ELEMENTAL)
        events = self._capture_events()

        self.game.summon(self.p1, minion)

        self.assertIn("SUMMON", events)
        self.assertNotIn("MINION_PLAYED", events)
        self.assertNotIn("ELEMENTAL_PLAYED", events)
        self.assertEqual(self.p1.get_tag(GameTag.CARDS_PLAYED_THIS_TURN, 0), 0)

    def test_minion_play_from_hand_fires_play_events(self):
        minion = self._minion()
        minion.set_tag(GameTag.RACE, Race.ELEMENTAL)
        minion.controller = self.p1
        minion.zone = Zone.HAND
        self.p1.hand.append(minion)
        events = self._capture_events()

        self.game.play_minion(self.p1, minion)

        self.assertIn("SUMMON", events)
        self.assertIn("MINION_PLAYED", events)
        self.assertIn("ELEMENTAL_PLAYED", events)
        self.assertEqual(self.p1.get_tag(GameTag.CARDS_PLAYED_THIS_TURN, 0), 1)

    def test_magnetic_attachment_from_hand_fires_play_event(self):
        host = self._minion(player=self.p1)
        host.set_tag(GameTag.RACE, Race.MECH)
        magnetic = self._minion("EXAMPLE_MAGNETIC")
        magnetic.controller = self.p1
        magnetic.zone = Zone.HAND
        self.p1.hand.append(magnetic)
        events = self._capture_events()

        self.game.play_minion(self.p1, magnetic, magnetic_target=host)

        self.assertIn("MINION_PLAYED", events)
        self.assertNotIn("SUMMON", events)
        self.assertEqual(self.p1.get_tag(GameTag.CARDS_PLAYED_THIS_TURN, 0), 1)
        self.assertNotIn(magnetic, self.p1.hand)
        self.assertNotIn(magnetic, self.p1.board)
        self.assertTrue(host.taunt)


class TestEventDispatchMutation(MechanicEdgeCaseTestCase):
    def test_listener_registered_during_broadcast_waits_for_next_event(self):
        calls = []

        class RegisterSecondListener(Action):
            def do(self, source, game, target=None):
                calls.append("registered")
                game.register_listener(
                    self_player,
                    EventListener("TEST_EVENT", RecordCall("second")),
                )

        class RecordCall(Action):
            def __init__(self, label):
                super().__init__()
                self.label = label

            def do(self, source, game, target=None):
                calls.append(self.label)

        self_player = self.p1
        self.game.register_listener(
            self.p1,
            EventListener("TEST_EVENT", RegisterSecondListener()),
        )

        self.game.broadcast("TEST_EVENT")
        self.assertEqual(calls, ["registered"])

        self.game.broadcast("TEST_EVENT")
        self.assertEqual(calls, ["registered", "registered", "second"])

    def test_listener_removed_during_broadcast_does_not_fire_later_in_same_event(self):
        calls = []

        class RemoveSecondListener(Action):
            def do(self, source, game, target=None):
                calls.append("removed")
                game.unregister_listener(self_player, second_listener)

        class RecordCall(Action):
            def do(self, source, game, target=None):
                calls.append("second")

        self_player = self.p1
        second_listener = EventListener("TEST_EVENT", RecordCall())
        self.game.register_listener(
            self.p1,
            EventListener("TEST_EVENT", RemoveSecondListener()),
        )
        self.game.register_listener(self.p1, second_listener)

        self.game.broadcast("TEST_EVENT")

        self.assertEqual(calls, ["removed"])

    def test_pending_choice_result_resolves_before_prequeued_sibling_actions(self):
        self.game._auto_resolve_choices = False
        victim = self._minion(player=self.p1, health=3)

        class CreateChoice(Action):
            def do(self, source, game, target=None):
                game._pending_choice = PendingChoice(
                    "effect",
                    [("destroy", "Destroy")],
                    source,
                    self_player,
                    lambda index: Destroy(victim),
                    requires_hand_space=False,
                )

        self_player = self.p1

        self.game.queue_action(CreateChoice(), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()
        self.assertIsNotNone(self.game._pending_choice)

        self.game.resolve_pending_choice(0)

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_choose_one_result_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)

        self.game.queue_action(
            ChooseOne(
                [("destroy", Destroy(victim))],
                index=0,
            ),
            source=self.p1,
        )
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_generated_tavern_spell_effect_resolves_before_prequeued_sibling_actions(self):
        target = self._minion(player=self.p1, health=1)

        self.game.queue_action(
            CastGeneratedTavernSpell(
                self.p1,
                "EXAMPLE_TAVERN_SPELL_EFFECT",
                target=target,
            ),
            source=self.p1,
        )
        self.game.queue_action(Hit(target, 1), source=self.p1)
        self.game.resolve_queue()

        self.assertFalse(target.dead)
        self.assertIn(target, self.p1.board)
        self.assertEqual(target.health, 1)
        self.assertEqual(target.max_health, 2)

    def test_spend_gold_trinket_effect_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)

        class DummyTrinket:
            data = type("Data", (), {"scripts": None})()

            @property
            def on_spend_gold(self):
                return Destroy(victim)

        self.p1.trinkets.append(DummyTrinket())
        self.p1.set_tag(GameTag.GOLD, 10)

        self.game.queue_action(SpendGold(self.p1, 1), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_avenge_result_resolves_before_prequeued_sibling_actions(self):
        avenge = self._minion("EXAMPLE_AVENGE", player=self.p1)
        avenge.set_tag(GameTag.AVENGE_TARGET, 1)

        self.game.queue_action(AvengeIncrement(self.p1), source=self.p1)
        self.game.queue_action(Hit(avenge, 2), source=self.p1)
        self.game.resolve_queue()

        self.assertIn(avenge, self.p1.board)
        self.assertEqual(avenge.health, avenge.max_health)
        self.assertFalse(avenge.get_tag(GameTag.DIVINE_SHIELD, False))

    def test_tavern_spell_trinket_effect_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_spell_cast(source, game):
                return Destroy(victim)

        class DummyTrinket:
            data = type("Data", (), {"scripts": DummyScripts})()

        self.p1.trinkets.append(DummyTrinket())

        self.game.queue_action(CastTavernSpell(self.p1), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_secret_reaction_action_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)
        played = self.game.create_minion("EXAMPLE_VANILLA")
        played.controller = self.p2
        played.zone = Zone.HAND
        self.p2.hand.append(played)
        secret = self.game.create_spell("BG_SECRET_OBJECTION")

        class DummyScripts:
            @staticmethod
            def secret_trigger(
                source,
                game,
                event_name,
                acting_player=None,
                **kwargs,
            ):
                if event_name == "BEFORE_MINION_PLAYED":
                    return {"cancel": True, "actions": [Destroy(victim)]}
                return None

        old_scripts = secret.data.scripts
        secret.data.scripts = DummyScripts
        try:
            self.game.put_secret(self.p1, secret)
            self.game.queue_action(PlayMinion(self.p2, played), source=self.p2)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            secret.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertEqual(self.p1.secrets, [])
        self.assertEqual(played.zone, Zone.REMOVED)

    def test_non_cancel_secret_reaction_action_resolves_before_play_continues(self):
        victim = self._minion(player=self.p1, health=3)
        played = self.game.create_minion("EXAMPLE_VANILLA")
        played.controller = self.p2
        played.zone = Zone.HAND
        self.p2.hand.append(played)
        secret = self.game.create_spell("BG_SECRET_OBJECTION")

        class DummyScripts:
            @staticmethod
            def secret_trigger(
                source,
                game,
                event_name,
                acting_player=None,
                **kwargs,
            ):
                if event_name == "BEFORE_MINION_PLAYED":
                    return {"cancel": False, "actions": [Destroy(victim)]}
                return None

        old_scripts = secret.data.scripts
        secret.data.scripts = DummyScripts
        try:
            self.game.put_secret(self.p1, secret)
            self.game.queue_action(PlayMinion(self.p2, played), source=self.p2)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            secret.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertEqual(self.p1.secrets, [])
        self.assertIn(played, self.p2.board)

    def test_trigger_battlecry_effect_resolves_before_prequeued_sibling_actions(self):
        trigger = self._minion(player=self.p1)
        victim = self._minion(player=self.p1, health=3)
        trigger._script_overrides["battlecry"] = lambda source, game: Destroy(victim)

        self.game.queue_action(TriggerBattlecry(trigger), source=trigger)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_play_minion_battlecry_resolves_before_prequeued_sibling_actions(self):
        played = self.game.create_minion("EXAMPLE_VANILLA")
        played.controller = self.p1
        played.zone = Zone.HAND
        self.p1.hand.append(played)
        victim = self._minion(player=self.p1, health=3)
        played._script_overrides["battlecry"] = lambda source, game: Destroy(victim)

        self.game.queue_action(PlayMinion(self.p1, played), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertIn(played, self.p1.board)

    def test_play_minion_on_summon_resolves_before_prequeued_sibling_actions(self):
        played = self.game.create_minion("EXAMPLE_VANILLA")
        played.controller = self.p1
        played.zone = Zone.HAND
        self.p1.hand.append(played)
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_summon(source, game):
                return Destroy(victim)

        old_scripts = played.data.scripts
        played.data.scripts = DummyScripts
        try:
            self.game.queue_action(PlayMinion(self.p1, played), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            played.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertIn(played, self.p1.board)

    def test_summon_action_on_summon_resolves_before_prequeued_sibling_actions(self):
        summoned = self.game.create_minion("EXAMPLE_VANILLA")
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_summon(source, game):
                return Destroy(victim)

        old_scripts = summoned.data.scripts
        summoned.data.scripts = DummyScripts
        try:
            self.game.queue_action(Summon(self.p1, summoned), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            summoned.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertIn(summoned, self.p1.board)

    def test_buy_minion_hand_entry_resolves_before_prequeued_sibling_actions(self):
        bought = self.game.create_minion("EXAMPLE_VANILLA")
        bought.controller = self.p1
        bought.zone = Zone.TAVERN
        bought.set_tag(GameTag.COST, 1)
        self.p1.tavern.append(bought)
        self.p1.set_tag(GameTag.GOLD, 10)
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_enter_hand(source, game):
                return Destroy(victim)

        class BuyFromTavern(Action):
            def do(inner_self, source, game, target=None):
                game.buy_minion(self.p1, bought)

        old_scripts = bought.data.scripts
        bought.data.scripts = DummyScripts
        try:
            self.game.queue_action(BuyFromTavern(), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            bought.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertIn(bought, self.p1.hand)
        self.assertEqual(self.p1.gold, 9)

    def test_buy_spell_hand_entry_resolves_before_prequeued_sibling_actions(self):
        spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL_EFFECT")
        spell.controller = self.p1
        spell.zone = Zone.TAVERN
        spell.set_tag(GameTag.COST, 1)
        self.p1.tavern.append(spell)
        self.p1.set_tag(GameTag.GOLD, 10)
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_enter_hand(source, game):
                return Destroy(victim)

        class BuySpellFromTavern(Action):
            def do(inner_self, source, game, target=None):
                game.buy_spell(self.p1, spell)

        old_scripts = spell.data.scripts
        spell.data.scripts = DummyScripts
        try:
            self.game.queue_action(BuySpellFromTavern(), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            spell.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)
        self.assertIn(spell, self.p1.hand)
        self.assertEqual(self.p1.gold, 9)

    def test_damage_trinket_effect_resolves_before_prequeued_sibling_actions(self):
        damaged = self._minion(player=self.p1, health=5)
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_friendly_damage(source, game, **kwargs):
                return Destroy(victim)

        class DummyTrinket:
            data = type("Data", (), {"scripts": DummyScripts})()

        self.p1.trinkets.append(DummyTrinket())

        self.game.queue_action(Hit(damaged, 1), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_combat_death_trinket_effect_resolves_before_prequeued_sibling_actions(self):
        dying = self._minion(player=self.p1, health=1)
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_friendly_death_combat(source, game, **kwargs):
                return Destroy(victim)

        class DummyTrinket:
            data = type("Data", (), {"scripts": DummyScripts})()

        self.p1.trinkets.append(DummyTrinket())
        self.game.step = Step.COMBAT
        self.game.in_combat = True

        self.game.queue_action(Destroy(dying), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_fodder_consume_buff_resolves_before_prequeued_sibling_actions(self):
        demon = self._minion(player=self.p1, health=5)
        consumed = self._minion(player=self.p1, health=5)

        self.game.queue_action(FodderConsume(demon, consumed), source=demon)
        self.game.queue_action(Hit(demon, 6), source=self.p1)
        self.game.resolve_queue()

        self.assertFalse(demon.dead)
        self.assertIn(demon, self.p1.board)
        self.assertEqual(demon.max_health, 10)
        self.assertEqual(demon.health, 4)
        self.assertNotIn(consumed, self.p1.board)

    def test_cast_spell_on_target_effect_resolves_before_prequeued_sibling_actions(self):
        target = self._minion(player=self.p1, health=1)

        self.game.queue_action(
            CastSpellOnTarget(self.p1, "EXAMPLE_TAVERN_SPELL_EFFECT", target),
            source=self.p1,
        )
        self.game.queue_action(Hit(target, 1), source=self.p1)
        self.game.resolve_queue()

        self.assertFalse(target.dead)
        self.assertIn(target, self.p1.board)
        self.assertEqual(target.max_health, 2)
        self.assertEqual(target.health, 1)

    def test_hero_power_effect_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def hero_power(player, game):
                return Destroy(victim)

        old_scripts = self.p1.data.scripts
        self.p1.data.scripts = DummyScripts
        try:
            self.game.queue_action(UseHeroPower(self.p1), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            self.p1.data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_anomaly_upgrade_effect_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_upgrade(source, game):
                return Destroy(victim)

        class DummyAnomaly:
            data = type("Data", (), {"scripts": DummyScripts})()

        self.game.active_anomaly = DummyAnomaly()
        self.p1.set_tag(GameTag.GOLD, 10)

        self.game.queue_action(UpgradeTavern(self.p1), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_transform_on_summon_effect_resolves_before_prequeued_sibling_actions(self):
        original = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_summon(source, game):
                return Destroy(victim)

        vanilla_data = CARDS.get("EXAMPLE_VANILLA")
        old_scripts = vanilla_data.scripts
        vanilla_data.scripts = DummyScripts
        try:
            self.game.queue_action(Transform(original, "EXAMPLE_VANILLA"), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            vanilla_data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)

    def test_random_generated_tavern_spell_resolves_before_prequeued_sibling_actions(self):
        target = self._minion(player=self.p1, health=1)

        class FixedRandomGeneratedSpell(CastRandomGeneratedTavernSpell):
            def _candidate_spell_ids(self, game):
                return ["EXAMPLE_TAVERN_SPELL_EFFECT"]

        self.game.queue_action(FixedRandomGeneratedSpell(self.p1), source=self.p1)
        self.game.queue_action(Hit(target, 1), source=self.p1)
        self.game.resolve_queue()

        self.assertFalse(target.dead)
        self.assertIn(target, self.p1.board)
        self.assertEqual(target.max_health, 2)
        self.assertEqual(target.health, 1)

    def test_play_spell_effect_resolves_before_prequeued_sibling_actions(self):
        self.game.in_combat = True
        target = self._minion(player=self.p1, health=1)
        spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL_EFFECT")
        spell.controller = self.p1
        spell.zone = Zone.HAND
        self.p1.hand.append(spell)

        self.game.queue_action(Hit(target, 1), source=self.p1)
        self.game.play_spell(self.p1, spell)

        self.assertFalse(target.dead)
        self.assertIn(target, self.p1.board)
        self.assertEqual(target.max_health, 2)
        self.assertEqual(target.health, 1)

    def test_play_spell_does_not_drain_prequeued_sibling_before_returning(self):
        spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        spell.controller = self.p1
        spell.zone = Zone.HAND
        self.p1.hand.append(spell)
        victim = self._minion(player=self.p1, health=3)
        observed_after_play = []

        class PlaySpellAndObserve(Action):
            def do(inner_self, source, game, target=None):
                game.play_spell(self.p1, spell)
                observed_after_play.append(victim.max_health)

        self.game.queue_action(PlaySpellAndObserve(), source=self.p1)
        self.game.queue_action(Buff(victim, health=10), source=self.p1)
        self.game.resolve_queue()

        self.assertEqual(observed_after_play, [3])
        self.assertEqual(victim.max_health, 13)

    def test_add_to_hand_enter_hand_effect_resolves_before_prequeued_sibling_actions(self):
        victim = self._minion(player=self.p1, health=3)

        class DummyScripts:
            @staticmethod
            def on_enter_hand(source, game):
                return Destroy(victim)

        vanilla_data = CARDS.get("EXAMPLE_VANILLA")
        old_scripts = vanilla_data.scripts
        vanilla_data.scripts = DummyScripts
        try:
            self.game.queue_action(AddToHand(self.p1, "EXAMPLE_VANILLA"), source=self.p1)
            self.game.queue_action(Buff(victim, health=10), source=self.p1)
            self.game.resolve_queue()
        finally:
            vanilla_data.scripts = old_scripts

        self.assertTrue(victim.dead)
        self.assertEqual(victim.max_health, 3)
        self.assertNotIn(victim, self.p1.board)


class TestZoneIntegrity(MechanicEdgeCaseTestCase):
    def _queue_result(self, result, source=None):
        if isinstance(result, (list, tuple)):
            for action in result:
                self.game.queue_action(action, source=source)
        elif result is not None:
            self.game.queue_action(result, source=source)

    def test_remove_minion_action_removes_board_reference_and_repairs_positions(self):
        left = self._minion(player=self.p1)
        target = self._minion(player=self.p1)
        right = self._minion(player=self.p1)

        self.game.queue_action(RemoveMinion(target))
        self.game.resolve_queue()

        self.assertEqual(self.p1.board, [left, right])
        self.assertEqual(left.zone_position, 0)
        self.assertEqual(right.zone_position, 1)
        self.assertEqual(target.zone, Zone.GRAVEYARD)
        self.assertIn(target, self.p1.graveyard)
        self.assertNotIn(target, self.p1.hand)
        self.assertNotIn(target, self.p1.tavern)

    def test_add_to_hand_moves_tavern_entity_out_of_tavern(self):
        tavern_minion = self._minion()
        tavern_minion.controller = self.p1
        tavern_minion.zone = Zone.TAVERN
        self.p1.tavern.append(tavern_minion)

        result = self.game.add_to_hand(self.p1, tavern_minion)

        self.assertTrue(result)
        self.assertIn(tavern_minion, self.p1.hand)
        self.assertNotIn(tavern_minion, self.p1.tavern)
        self.assertEqual(tavern_minion.zone, Zone.HAND)

    def test_add_to_hand_moves_board_entity_and_repairs_positions(self):
        left = self._minion(player=self.p1)
        target = self._minion(player=self.p1)
        right = self._minion(player=self.p1)

        result = self.game.add_to_hand(self.p1, target, check_triple=False)

        self.assertTrue(result)
        self.assertEqual(self.p1.board, [left, right])
        self.assertEqual([m.zone_position for m in self.p1.board], [0, 1])
        self.assertIn(target, self.p1.hand)
        self.assertNotIn(target, self.p1.board)
        self.assertEqual(target.zone, Zone.HAND)
        self.assertFalse(target.dead)

    def test_summon_moves_entity_out_of_previous_owner_board(self):
        left = self._minion(player=self.p2)
        moving = self._minion(player=self.p2)
        right = self._minion(player=self.p2)

        result = self.game.summon(self.p1, moving)

        self.assertTrue(result)
        self.assertEqual(self.p1.board, [moving])
        self.assertEqual(self.p2.board, [left, right])
        self.assertEqual([m.zone_position for m in self.p2.board], [0, 1])
        self.assertIs(moving.controller, self.p1)
        self.assertEqual(moving.zone, Zone.PLAY)
        self.assertEqual(moving.zone_position, 0)

    def test_move_to_board_moves_entity_out_of_previous_owner_board(self):
        left = self._minion(player=self.p2)
        moving = self._minion(player=self.p2)
        right = self._minion(player=self.p2)

        result = self.game.move_to_board(self.p1, moving)

        self.assertTrue(result)
        self.assertEqual(self.p1.board, [moving])
        self.assertEqual(self.p2.board, [left, right])
        self.assertEqual([m.zone_position for m in self.p2.board], [0, 1])
        self.assertIs(moving.controller, self.p1)
        self.assertEqual(moving.zone, Zone.PLAY)
        self.assertEqual(moving.zone_position, 0)

    def test_add_to_hand_full_hand_preserves_source_zone(self):
        self._fill_hand(self.p1)
        tavern_minion = self._minion()
        tavern_minion.controller = self.p1
        tavern_minion.zone = Zone.TAVERN
        self.p1.tavern.append(tavern_minion)

        result = self.game.add_to_hand(self.p1, tavern_minion)

        self.assertFalse(result)
        self.assertNotIn(tavern_minion, self.p1.hand)
        self.assertIn(tavern_minion, self.p1.tavern)
        self.assertEqual(tavern_minion.zone, Zone.TAVERN)

    def test_sold_minion_does_not_count_as_death_or_graveyard(self):
        left = self._minion(player=self.p1)
        sold = self._minion(player=self.p1)
        right = self._minion(player=self.p1)

        self.game.sell_minion(self.p1, sold)

        self.assertEqual(self.p1.board, [left, right])
        self.assertEqual([m.zone_position for m in self.p1.board], [0, 1])
        self.assertEqual(sold.zone, Zone.REMOVED)
        self.assertFalse(sold.dead)
        self.assertNotIn(sold, self.p1.graveyard)

    def test_minion_sold_event_sees_committed_sale_state(self):
        left = self._minion(player=self.p1)
        sold = self._minion(player=self.p1)
        right = self._minion(player=self.p1)
        self.p1.set_tag(GameTag.GOLD, 4)
        seen = []
        test_case = self

        class CaptureSaleState(Action):
            def do(self, source, game, target=None):
                seen.append(
                    (
                        target is sold,
                        sold.zone,
                        sold in test_case.p1.board,
                        tuple(test_case.p1.board),
                        tuple(m.zone_position for m in test_case.p1.board),
                        test_case.p1.gold,
                        sold.dead,
                        sold in test_case.p1.graveyard,
                    )
                )

        self.game.register_listener(
            self.p1,
            EventListener(
                "MINION_SOLD",
                CaptureSaleState(),
                condition=lambda event_minion, event_player: event_minion is sold
                and event_player is self.p1,
            ),
        )

        self.game.sell_minion(self.p1, sold)

        self.assertEqual(
            seen,
            [
                (
                    True,
                    Zone.REMOVED,
                    False,
                    (left, right),
                    (0, 1),
                    5,
                    False,
                    False,
                )
            ],
        )

    def test_remove_all_minions_gain_gold_trinket_uses_graveyard_consistently(self):
        left = self._minion(player=self.p1)
        right = self._minion(player=self.p1)
        trinket = self._equip_trinket("BG32_MagicItem_844")
        old_gold = self.p1.gold

        result = trinket.data.scripts.on_summon(trinket, self.game)
        self._queue_result(result, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(self.p1.board, [])
        self.assertEqual(self.p1.gold, old_gold + 6)
        self.assertEqual(left.zone, Zone.GRAVEYARD)
        self.assertEqual(right.zone, Zone.GRAVEYARD)
        self.assertTrue(left.dead)
        self.assertTrue(right.dead)
        self.assertIn(left, self.p1.graveyard)
        self.assertIn(right, self.p1.graveyard)

    def test_jandice_swap_preserves_board_slot_and_repairs_positions(self):
        from hsrl.cards.heroes.scripts import JandiceSwapScript

        left = self._minion(player=self.p1)
        target = self._minion(player=self.p1)
        right = self._minion(player=self.p1)
        tavern_minion = self._minion()
        tavern_minion.controller = self.p1
        tavern_minion.zone = Zone.TAVERN
        self.p1.tavern.append(tavern_minion)

        class FixedChoice:
            def __init__(self, choices):
                self.choices = list(choices)

            def choice(self, candidates):
                chosen = self.choices.pop(0)
                if chosen not in candidates:
                    raise AssertionError("fixed choice is not in candidates")
                return chosen

        self.game.rng = FixedChoice([tavern_minion])

        action = JandiceSwapScript.hero_power(self.p1, self.game)
        self.game.queue_action(action, source=self.p1)
        self.game.resolve_queue()
        self.assertTrue(self.game.has_pending_target())
        candidates = self.game.get_pending_target_candidates()
        self.game.resolve_pending_target(candidates.index(target))

        self.assertEqual(self.p1.board, [left, tavern_minion, right])
        self.assertEqual([m.zone_position for m in self.p1.board], [0, 1, 2])
        self.assertNotIn(target, self.p1.board)
        self.assertIn(target, self.p1.tavern)
        self.assertEqual(target.zone, Zone.TAVERN)
        self.assertEqual(tavern_minion.zone, Zone.PLAY)

    def test_hooktusk_remove_discover_records_removed_minion_in_graveyard(self):
        from hsrl.cards.heroes.scripts import HooktuskDiscoverScript

        target = self._minion(player=self.p1)
        target.set_tag(GameTag.TECH_LEVEL, 2)
        self.game._auto_resolve_choices = False

        result = HooktuskDiscoverScript.hero_power(self.p1, self.game)
        self.game.queue_action(result, source=self.p1)
        self.game.resolve_queue()
        self.assertTrue(self.game.has_pending_target())
        self.game.resolve_pending_target(0)

        self.assertEqual(self.p1.board, [])
        self.assertEqual(target.zone, Zone.GRAVEYARD)
        self.assertTrue(target.dead)
        self.assertIn(target, self.p1.graveyard)
        self.assertIsNotNone(self.game._pending_choice)

    def test_fodder_consume_board_minion_records_removed_minion_in_graveyard(self):
        demon = self._minion(player=self.p1, atk=2, health=3)
        consumed = self._minion(player=self.p1, atk=5, health=7)
        right = self._minion(player=self.p1)

        self.game.queue_action(FodderConsume(demon, consumed), source=demon)
        self.game.resolve_queue()

        self.assertEqual(self.p1.board, [demon, right])
        self.assertEqual([m.zone_position for m in self.p1.board], [0, 1])
        self.assertEqual(consumed.zone, Zone.GRAVEYARD)
        self.assertTrue(consumed.dead)
        self.assertIn(consumed, self.p1.graveyard)
        self.assertEqual(demon.atk, 7)
        self.assertEqual(demon.max_health, 10)

    def test_fodder_consume_hand_minion_records_removed_minion_in_graveyard(self):
        demon = self._minion(player=self.p1, atk=2, health=3)
        consumed = self.game.create_minion("EXAMPLE_VANILLA")
        consumed.controller = self.p1
        consumed.zone = Zone.HAND
        consumed.set_tag(GameTag.BASE_ATK, 4)
        consumed.set_tag(GameTag.BASE_HEALTH, 6)
        consumed.set_tag(GameTag.HEALTH, 6)
        self.p1.hand.append(consumed)

        self.game.queue_action(FodderConsume(demon, consumed), source=demon)
        self.game.resolve_queue()

        self.assertNotIn(consumed, self.p1.hand)
        self.assertEqual(consumed.zone, Zone.GRAVEYARD)
        self.assertTrue(consumed.dead)
        self.assertIn(consumed, self.p1.graveyard)
        self.assertEqual(demon.atk, 6)
        self.assertEqual(demon.max_health, 9)


class TestCopySilenceOverflowAndGeneration(MechanicEdgeCaseTestCase):
    def _play_murloc_from_hand(self):
        murloc = self.game.create_minion("EXAMPLE_VANILLA")
        murloc.controller = self.p1
        murloc.zone = Zone.HAND
        murloc.set_tag(GameTag.RACE, Race.MURLOC)
        self.p1.hand.append(murloc)
        self.game.play_minion(self.p1, murloc)
        self.game.resolve_queue()

    def test_clone_of_silenced_enchanted_minion_keeps_silenced_state_without_buffs(self):
        original = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        self.game.queue_action(Buff(original, atk=4, health=4))
        self.game.resolve_queue()
        self.assertEqual(len(original._buffs), 1)

        self.game.queue_action(Silence(original))
        self.game.resolve_queue()
        self.assertTrue(original.has_tag(GameTag.SILENCED))
        self.assertEqual(len(original._buffs), 0)

        clone_action = CloneMinion(original)
        self.game.queue_action(clone_action)
        self.game.resolve_queue()

        clone = clone_action.clone
        self.assertIsNotNone(clone)
        self.assertTrue(clone.has_tag(GameTag.SILENCED))
        self.assertEqual(len(clone._buffs), 0)
        self.assertIsNone(clone.deathrattle)

    def test_full_board_summon_does_not_mutate_overflow_minion(self):
        for _ in range(7):
            self._minion(player=self.p1)
        overflow = self._minion()

        self.game.queue_action(Summon(self.p1, overflow))
        self.game.resolve_queue()

        self.assertEqual(len(self.p1.board), 7)
        self.assertNotIn(overflow, self.p1.board)
        self.assertIsNone(overflow.controller)
        self.assertEqual(overflow.zone, Zone.SETASIDE)

    def test_successful_summon_moves_hand_minion_out_of_hand(self):
        minion = self._minion()
        minion.controller = self.p1
        minion.zone = Zone.HAND
        self.p1.hand.append(minion)

        self.game.queue_action(Summon(self.p1, minion))
        self.game.resolve_queue()

        self.assertNotIn(minion, self.p1.hand)
        self.assertIn(minion, self.p1.board)
        self.assertEqual(self.p1.board.count(minion), 1)
        self.assertEqual(minion.zone, Zone.PLAY)

    def test_successful_summon_moves_tavern_minion_out_of_tavern(self):
        minion = self._minion()
        minion.controller = self.p1
        minion.zone = Zone.TAVERN
        self.p1.tavern.append(minion)

        self.game.queue_action(Summon(self.p1, minion))
        self.game.resolve_queue()

        self.assertNotIn(minion, self.p1.tavern)
        self.assertIn(minion, self.p1.board)
        self.assertEqual(self.p1.board.count(minion), 1)
        self.assertEqual(minion.zone, Zone.PLAY)

    def test_summon_existing_board_minion_does_not_duplicate_it(self):
        minion = self._minion(player=self.p1)

        self.game.queue_action(Summon(self.p1, minion))
        self.game.resolve_queue()

        self.assertEqual(self.p1.board.count(minion), 1)
        self.assertEqual(len(self.p1.board), 1)

    def test_stale_combat_phase_summon_does_not_fire_combat_summon_hooks(self):
        self.game.step = Step.COMBAT
        self.game.in_combat = False
        calls = []

        def capture_trinket_event(player, name, **kwargs):
            calls.append((player, name, kwargs.get("summoned")))

        self.game._dispatch_trinket_event = capture_trinket_event
        minion = self._minion()

        self.game.queue_action(Summon(self.p1, minion))
        self.game.resolve_queue()

        self.assertIn(minion, self.p1.board)
        self.assertEqual(self.game._combat_summon_log, [])
        self.assertEqual(calls, [])

    def test_full_board_summon_from_hand_does_not_consume_card(self):
        for _ in range(7):
            self._minion(player=self.p1)
        overflow = self._minion()
        overflow.controller = self.p1
        overflow.zone = Zone.HAND
        self.p1.hand.append(overflow)

        self.game.queue_action(Summon(self.p1, overflow))
        self.game.resolve_queue()

        self.assertEqual(len(self.p1.board), 7)
        self.assertIn(overflow, self.p1.hand)
        self.assertNotIn(overflow, self.p1.board)
        self.assertEqual(overflow.zone, Zone.HAND)

    def test_eot_steal_highest_tavern_minion_respects_full_hand(self):
        trinket = self._equip_trinket("BG32_MagicItem_817")
        self._fill_hand(self.p1)
        low = self._minion()
        high = self._minion()
        low.set_tag(GameTag.TECH_LEVEL, 1)
        high.set_tag(GameTag.TECH_LEVEL, 6)
        low.controller = self.p1
        high.controller = self.p1
        low.zone = Zone.TAVERN
        high.zone = Zone.TAVERN
        self.p1.tavern.extend([low, high])

        result = trinket.data.scripts.end_of_turn(trinket, self.game)
        if result is not None:
            self.game.queue_action(result, source=trinket)
        self.game.resolve_queue()

        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        self.assertIn(high, self.p1.tavern)
        self.assertEqual(high.zone, Zone.TAVERN)
        self.assertIs(high.controller, self.p1)

    def test_whelp_smuggler_trinket_generated_card_is_owned_and_hand_capped(self):
        trinket = self._equip_trinket("BG30_MagicItem_825")

        result = trinket.data.scripts.on_summon(trinket, self.game)
        if result is not None:
            self.game.queue_action(result, source=trinket)
        self.game.resolve_queue()

        generated = [card for card in self.p1.hand if card.get_tag(GameTag.CARD_ID) == "BG21_013"]
        self.assertEqual(len(generated), 1)
        self.assertIs(generated[0].controller, self.p1)
        self.assertEqual(generated[0].zone, Zone.HAND)

        self.p1.hand.clear()
        self._fill_hand(self.p1)
        result = trinket.data.scripts.on_summon(trinket, self.game)
        if result is not None:
            self.game.queue_action(result, source=trinket)
        self.game.resolve_queue()
        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        self.assertNotIn("BG21_013", [card.get_tag(GameTag.CARD_ID) for card in self.p1.hand])

    def test_bought_in_hand_minion_registers_on_enter_hand_listener(self):
        bream = self.game.create_minion("BG26_137")
        bream.controller = self.p1
        bream.zone = Zone.TAVERN
        self.p1.tavern.append(bream)
        self.p1.gold = 99
        base_atk = bream.atk
        base_health = bream.max_health

        self.game.buy_minion(self.p1, bream)
        self.assertIn(bream, self.p1.hand)

        self._play_murloc_from_hand()

        self.assertEqual(bream.atk, base_atk + 5)
        self.assertEqual(bream.max_health, base_health + 5)

    def test_discovered_in_hand_minion_registers_on_enter_hand_listener(self):
        self.game._auto_resolve_choices = False
        self.game.queue_action(DiscoverMinion(self.p1, card_id_filter={"BG26_137"}))
        self.game.resolve_queue()
        self.assertIsNotNone(self.game._pending_choice)

        self.game.resolve_pending_choice(0)
        bream = next(card for card in self.p1.hand
                     if card.get_tag(GameTag.CARD_ID) == "BG26_137")
        base_atk = bream.atk
        base_health = bream.max_health

        self._play_murloc_from_hand()

        self.assertEqual(bream.atk, base_atk + 5)
        self.assertEqual(bream.max_health, base_health + 5)

    def test_triple_combined_in_hand_minion_registers_on_enter_hand_listener(self):
        for _ in range(3):
            bream = self.game.create_minion("BG26_137")
            self.game.add_to_hand(self.p1, bream)

        breams = [
            card for card in self.p1.hand
            if card.get_tag(GameTag.CARD_ID) == "BG26_137"
        ]
        self.assertEqual(len(breams), 1)
        golden_bream = breams[0]
        self.assertTrue(golden_bream.is_golden)
        base_atk = golden_bream.atk
        base_health = golden_bream.max_health

        self._play_murloc_from_hand()

        self.assertEqual(golden_bream.atk, base_atk + 5)
        self.assertEqual(golden_bream.max_health, base_health + 5)

    def test_pending_discover_minion_respects_hand_filling_before_choice(self):
        self.game._auto_resolve_choices = False
        while len(self.p1.hand) < MAX_HAND_SIZE - 1:
            filler = self.game.create_minion("EXAMPLE_VANILLA")
            filler.controller = self.p1
            filler.zone = Zone.HAND
            self.p1.hand.append(filler)

        self.game.queue_action(DiscoverMinion(self.p1))
        self.game.resolve_queue()
        self.assertIsNotNone(self.game._pending_choice)

        final_filler = self.game.create_minion("EXAMPLE_VANILLA")
        final_filler.controller = self.p1
        final_filler.zone = Zone.HAND
        self.p1.hand.append(final_filler)

        self.game.resolve_pending_choice(0)

        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)

    def test_pending_discover_spell_respects_hand_filling_before_choice(self):
        self.game._auto_resolve_choices = False
        while len(self.p1.hand) < MAX_HAND_SIZE - 1:
            filler = self.game.create_minion("EXAMPLE_VANILLA")
            filler.controller = self.p1
            filler.zone = Zone.HAND
            self.p1.hand.append(filler)

        self.game.queue_action(DiscoverSpell(self.p1))
        self.game.resolve_queue()
        self.assertIsNotNone(self.game._pending_choice)

        final_filler = self.game.create_minion("EXAMPLE_VANILLA")
        final_filler.controller = self.p1
        final_filler.zone = Zone.HAND
        self.p1.hand.append(final_filler)

        self.game.resolve_pending_choice(0)

        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)

    def test_generated_spell_play_does_not_consume_next_purchase_discount(self):
        self.p1.set_tag(GameTag.GOLD, 10)
        self.p1.set_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 2)
        generated = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        generated.controller = self.p1
        generated.zone = Zone.HAND
        self.p1.hand.append(generated)

        self.game.play_spell(self.p1, generated)

        self.assertEqual(self.p1.get_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 0), 2)

        tavern_spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        tavern_spell.controller = self.p1
        tavern_spell.zone = Zone.TAVERN
        self.p1.tavern.append(tavern_spell)
        old_gold = self.p1.gold

        self.game.buy_spell(self.p1, tavern_spell)

        self.assertEqual(self.p1.gold, old_gold)
        self.assertEqual(self.p1.get_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 0), 0)

    def test_fully_discounted_spell_purchase_does_not_emit_gold_spent(self):
        self.p1.set_tag(GameTag.GOLD, 10)
        self.p1.set_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 99)
        spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        spell.controller = self.p1
        spell.zone = Zone.TAVERN
        self.p1.tavern.append(spell)
        seen = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name == "GOLD_SPENT":
                seen.append(args)
            return original_broadcast(name, *args)

        self.game.broadcast = capture
        old_gold = self.p1.gold

        self.game.buy_spell(self.p1, spell)

        self.assertIn(spell, self.p1.hand)
        self.assertEqual(self.p1.gold, old_gold)
        self.assertEqual(self.p1.get_tag(GameTag.GOLD_SPENT_THIS_TURN, 0), 0)
        self.assertEqual(seen, [])

    def test_health_cost_spell_purchase_does_not_count_as_gold_spent(self):
        self.p1.set_tag(GameTag.GOLD, 0)
        self.p1.set_tag(GameTag.HEALTH_COST_SPELL, 1)
        spell = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        spell.controller = self.p1
        spell.zone = Zone.TAVERN
        self.p1.tavern.append(spell)
        seen = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name == "GOLD_SPENT":
                seen.append(args)
            return original_broadcast(name, *args)

        self.game.broadcast = capture
        old_health = self.p1.health

        self.game.buy_spell(self.p1, spell)

        self.assertIn(spell, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - spell.cost)
        self.assertEqual(self.p1.get_tag(GameTag.GOLD_SPENT_THIS_TURN, 0), 0)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_SPELL, 0), 0)
        self.assertEqual(seen, [])

    def test_stacked_health_cost_spell_purchase_consumes_one_charge(self):
        self.p1.set_tag(GameTag.GOLD, 0)
        self.p1.set_tag(GameTag.HEALTH_COST_SPELL, 2)
        first = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        second = self.game.create_spell("EXAMPLE_TAVERN_SPELL")
        for spell in (first, second):
            spell.controller = self.p1
            spell.zone = Zone.TAVERN
            self.p1.tavern.append(spell)
        old_health = self.p1.health

        self.game.buy_spell(self.p1, first)

        self.assertIn(first, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - first.cost)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_SPELL, 0), 1)

        self.game.buy_spell(self.p1, second)

        self.assertIn(second, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - first.cost - second.cost)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_SPELL, 0), 0)

    def test_health_cost_minion_purchase_does_not_count_as_gold_spent(self):
        self.p1.set_tag(GameTag.GOLD, 0)
        self.p1.set_tag(GameTag.HEALTH_COST_DEMON, 1)
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.controller = self.p1
        minion.zone = Zone.TAVERN
        minion.set_tag(GameTag.RACE, Race.DEMON)
        minion.set_tag(GameTag.COST, 3)
        self.p1.tavern.append(minion)
        seen = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name == "GOLD_SPENT":
                seen.append(args)
            return original_broadcast(name, *args)

        self.game.broadcast = capture
        old_health = self.p1.health

        self.game.buy_minion(self.p1, minion)

        self.assertIn(minion, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - 3)
        self.assertEqual(self.p1.get_tag(GameTag.GOLD_SPENT_THIS_TURN, 0), 0)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_DEMON, 0), 0)
        self.assertEqual(seen, [])

    def test_stacked_health_cost_demon_purchase_consumes_one_charge(self):
        self.p1.set_tag(GameTag.GOLD, 0)
        self.p1.set_tag(GameTag.HEALTH_COST_DEMON, 2)
        first = self.game.create_minion("EXAMPLE_VANILLA")
        second = self.game.create_minion("EXAMPLE_VANILLA")
        for minion in (first, second):
            minion.controller = self.p1
            minion.zone = Zone.TAVERN
            minion.set_tag(GameTag.RACE, Race.DEMON)
            minion.set_tag(GameTag.COST, 3)
            self.p1.tavern.append(minion)
        old_health = self.p1.health

        self.game.buy_minion(self.p1, first)

        self.assertIn(first, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - 3)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_DEMON, 0), 1)

        self.game.buy_minion(self.p1, second)

        self.assertIn(second, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - 6)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_DEMON, 0), 0)

    def test_health_cost_demon_purchase_treats_all_type_as_demon(self):
        self.p1.set_tag(GameTag.GOLD, 0)
        self.p1.set_tag(GameTag.HEALTH_COST_DEMON, 1)
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.controller = self.p1
        minion.zone = Zone.TAVERN
        minion.set_tag(GameTag.RACE, Race.ALL)
        minion.set_tag(GameTag.COST, 3)
        self.p1.tavern.append(minion)
        old_health = self.p1.health

        self.game.buy_minion(self.p1, minion)

        self.assertIn(minion, self.p1.hand)
        self.assertEqual(self.p1.health, old_health - 3)
        self.assertEqual(self.p1.gold, 0)
        self.assertEqual(self.p1.get_tag(GameTag.GOLD_SPENT_THIS_TURN, 0), 0)
        self.assertEqual(self.p1.get_tag(GameTag.HEALTH_COST_DEMON, 0), 0)

    def test_tavern_minion_cost_override_controls_buy_cost(self):
        self.p1.set_tag(GameTag.GOLD, 10)
        self.p1.set_tag(GameTag.TAVERN_MINION_COST_OVERRIDE, 2)
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.controller = self.p1
        minion.zone = Zone.TAVERN
        minion.set_tag(GameTag.COST, 3)
        self.p1.tavern.append(minion)
        seen = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name == "GOLD_SPENT":
                seen.append(args)
            return original_broadcast(name, *args)

        self.game.broadcast = capture

        self.game.buy_minion(self.p1, minion)

        self.assertIn(minion, self.p1.hand)
        self.assertEqual(self.p1.gold, 8)
        self.assertEqual(self.p1.get_tag(GameTag.GOLD_SPENT_THIS_TURN, 0), 2)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0], (self.p1, 2))

    def test_spellcraft_generation_respects_full_hand(self):
        self._fill_hand(self.p1)
        spellcraft_minion = self._minion("EXAMPLE_SPELLCRAFT_MINION", player=self.p1)

        self.game._generate_spellcraft_spells()

        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        self.assertNotIn(
            "EXAMPLE_SC_SPELL",
            [card.get_tag(GameTag.CARD_ID) for card in self.p1.hand],
        )
        self.assertIn(spellcraft_minion, self.p1.board)

    def test_spellcraft_generation_emits_add_to_hand_event(self):
        self._minion("EXAMPLE_SPELLCRAFT_MINION", player=self.p1)
        events = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            events.append((name, args))
            return original_broadcast(name, *args)

        self.game.broadcast = capture
        self.game._generate_spellcraft_spells()

        generated = self.p1.hand[0]
        self.assertTrue(any(
            name == "ADD_TO_HAND" and args[0] is self.p1 and args[1] is generated
            for name, args in events
        ))

    def test_spellcraft_generation_stops_at_hand_limit_with_multiple_sources(self):
        while len(self.p1.hand) < MAX_HAND_SIZE - 1:
            filler = self.game.create_minion("EXAMPLE_VANILLA")
            filler.controller = self.p1
            filler.zone = Zone.HAND
            self.p1.hand.append(filler)
        self._minion("EXAMPLE_SPELLCRAFT_MINION", player=self.p1)
        self._minion("EXAMPLE_SPELLCRAFT_MINION", player=self.p1)

        self.game._generate_spellcraft_spells()

        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        generated_ids = [card.get_tag(GameTag.CARD_ID) for card in self.p1.hand]
        self.assertEqual(generated_ids.count("EXAMPLE_SC_SPELL"), 1)

    def test_trinket_spellcraft_generation_respects_full_hand(self):
        self._fill_hand(self.p1)
        trinket = self._equip_trinket("BG30_MagicItem_714")

        self.game._generate_spellcraft_spells()

        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        self.assertNotIn(
            "BG30_MagicItem_714t",
            [card.get_tag(GameTag.CARD_ID) for card in self.p1.hand],
        )
        self.assertIn(trinket, self.p1.trinkets)

    def test_buddy_purchase_respects_full_hand_without_spending_gold(self):
        self._fill_hand(self.p1)
        self.p1._buddy_card_id = "EXAMPLE_VANILLA"
        self.p1._buddy_meter = self.p1._buddy_meter_max
        self.p1.gold = 10

        buddy = self.game.get_buddy(self.p1)

        self.assertIsNone(buddy)
        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        self.assertEqual(self.p1.gold, 10)
        self.assertFalse(self.p1._buddy_obtained)


class TestTemporaryUntilNextTurnEffects(MechanicEdgeCaseTestCase):
    def _cast_branns_blessing(self):
        from hsrl.cards.spells.scripts import BrannsBlessingSpellScript

        spell = self.game.create_spell("BG28_509")
        spell.controller = self.p1
        self.game.queue_action(
            BrannsBlessingSpellScript.on_play(spell, self.game),
            source=spell,
        )

    def test_stacked_until_next_turn_effect_expires_to_original_false(self):
        self._cast_branns_blessing()
        self._cast_branns_blessing()
        self.game.resolve_queue()

        self.assertTrue(self.p1.get_tag(GameTag.BATTLECRY_DOUBLED, False))
        self.assertEqual(len(self.game._deferred_actions), 1)

        self.game.process_deferred_actions()

        self.assertFalse(self.p1.get_tag(GameTag.BATTLECRY_DOUBLED, False))
        self.assertEqual(self.p1._until_next_turn_restore_values, {})

    def test_until_next_turn_effect_restores_preexisting_true_value(self):
        self.p1.set_tag(GameTag.BATTLECRY_DOUBLED, True)

        self._cast_branns_blessing()
        self._cast_branns_blessing()
        self.game.resolve_queue()
        self.game.process_deferred_actions()

        self.assertTrue(self.p1.get_tag(GameTag.BATTLECRY_DOUBLED, False))
        self.assertEqual(self.p1._until_next_turn_restore_values, {})


class TestSnapshotRestore(MechanicEdgeCaseTestCase):
    def _shared_pool_state(self):
        return {
            "minions": {
                tier: list(cards)
                for tier, cards in self.game.minion_pool._pools.items()
            },
            "spells": {
                tier: list(cards)
                for tier, cards in self.game.spell_pool._pools.items()
            },
        }

    def test_player_snapshot_can_be_reused_after_restored_entity_mutates(self):
        minion = self._minion(player=self.p1, atk=2, health=3)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.restore_player_state(self.p1, snapshot)
        self.p1.board[0].set_tag(GameTag.BASE_ATK, 99)
        self.p1.board[0].set_tag(GameTag.BASE_HEALTH, 99)
        self.p1.board[0].set_tag(GameTag.HEALTH, 99)

        self.game.restore_player_state(self.p1, snapshot)

        restored = self.p1.board[0]
        self.assertIs(restored, minion)
        self.assertEqual(restored.atk, 2)
        self.assertEqual(restored.max_health, 3)
        self.assertEqual(restored.health, 3)

    def test_player_snapshot_restores_temporary_tags_and_deferred_queue(self):
        from hsrl.cards.spells.scripts import BrannsBlessingSpellScript

        snapshot = self.game.snapshot_player_state(self.p1)
        spell = self.game.create_spell("BG28_509")
        spell.controller = self.p1

        self.game.queue_action(
            BrannsBlessingSpellScript.on_play(spell, self.game),
            source=spell,
        )
        self.game.resolve_queue()

        self.assertTrue(self.p1.get_tag(GameTag.BATTLECRY_DOUBLED, False))
        self.assertEqual(len(self.game._deferred_actions), 1)
        self.assertNotEqual(self.p1._until_next_turn_restore_values, {})

        self.game.restore_player_state(self.p1, snapshot)

        self.assertFalse(self.p1.get_tag(GameTag.BATTLECRY_DOUBLED, False))
        self.assertEqual(self.game._deferred_actions, [])
        self.assertEqual(self.p1._until_next_turn_restore_values, {})

    def test_player_snapshot_restores_event_listener_membership(self):
        target = self._minion(player=self.p1, health=10)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.register_listener(
            self.p1,
            EventListener("TURN_BEGIN", Buff(target, atk=5, health=5)),
        )

        self.game.restore_player_state(self.p1, snapshot)
        self.game.broadcast("TURN_BEGIN", self.p1)

        self.assertEqual(self.game._event_listeners, [])
        self.assertEqual(target.atk, 2)
        self.assertEqual(target.max_health, 10)

    def test_player_snapshot_restores_once_listener_removed_during_branch(self):
        target = self._minion(player=self.p1, health=10)
        listener = EventListener(
            "TURN_BEGIN",
            Buff(target, atk=5, health=5),
            once=True,
        )
        self.game.register_listener(self.p1, listener)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.broadcast("TURN_BEGIN", self.p1)
        self.assertNotIn((self.p1, listener), self.game._event_listeners)

        self.game.restore_player_state(self.p1, snapshot)
        self.game.broadcast("TURN_BEGIN", self.p1)

        self.assertEqual(target.atk, 7)
        self.assertEqual(target.max_health, 15)

    def test_player_snapshot_restores_listener_fields_without_branch_leaks(self):
        target = self._minion(player=self.p1, health=10)

        def condition(player):
            return player is self.p1

        listener = EventListener(
            "TURN_BEGIN",
            Buff(target, atk=5, health=5),
            condition=condition,
            once=True,
        )
        self.game.register_listener(self.p1, listener)
        snapshot = self.game.snapshot_player_state(self.p1)

        listener.event_name = "TURN_END"
        listener.action = Buff(target, atk=99, health=99)
        listener.condition = lambda player: False
        listener.once = False
        listener._branch_only_state = True

        self.game.restore_player_state(self.p1, snapshot)

        restored = self.game._event_listeners[0][1]
        self.assertIs(restored, listener)
        self.assertEqual(restored.event_name, "TURN_BEGIN")
        self.assertIs(restored.condition, condition)
        self.assertTrue(restored.once)
        self.assertFalse(hasattr(restored, "_branch_only_state"))

        self.game.broadcast("TURN_BEGIN", self.p1)

        self.assertEqual(target.atk, 7)
        self.assertEqual(target.max_health, 15)
        self.assertNotIn((self.p1, listener), self.game._event_listeners)

    def test_player_snapshot_restores_rng_state(self):
        snapshot = self.game.snapshot_player_state(self.p1)
        first_sequence = [self.game.rng.randrange(1_000_000) for _ in range(5)]

        self.game.restore_player_state(self.p1, snapshot)
        second_sequence = [self.game.rng.randrange(1_000_000) for _ in range(5)]

        self.assertEqual(second_sequence, first_sequence)

    def test_player_snapshot_restores_next_entity_id_counter(self):
        snapshot = self.game.snapshot_player_state(self.p1)
        first_created = self.game.create_minion("EXAMPLE_VANILLA")

        self.game.restore_player_state(self.p1, snapshot)
        second_created = self.game.create_minion("EXAMPLE_VANILLA")

        self.assertEqual(second_created.entity_id, first_created.entity_id)

    def test_player_snapshot_restores_combat_board_memory(self):
        remembered_enemy = self._minion(player=self.p2, atk=3, health=10)
        remembered_self = self._minion(player=self.p1, atk=4, health=12)
        other_player_memory = self._minion(player=self.p1, atk=5, health=14)
        self.p1.last_opponent_board = [remembered_enemy]
        self.p1.last_combat_board = [remembered_self]
        self.p2.last_opponent_board = [other_player_memory]

        snapshot = self.game.snapshot_player_state(self.p1)

        remembered_enemy.set_tag(GameTag.BASE_ATK, 99)
        remembered_enemy.set_tag(GameTag.BASE_HEALTH, 99)
        remembered_enemy.set_tag(GameTag.HEALTH, 99)
        remembered_self.set_tag(GameTag.BASE_ATK, 88)
        remembered_self.set_tag(GameTag.BASE_HEALTH, 88)
        remembered_self.set_tag(GameTag.HEALTH, 88)
        other_player_memory.set_tag(GameTag.BASE_ATK, 77)
        self.p1.last_opponent_board = []
        self.p1.last_combat_board = []
        self.p2.last_opponent_board = []

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.p1.last_opponent_board, [remembered_enemy])
        self.assertEqual(self.p1.last_combat_board, [remembered_self])
        self.assertEqual(self.p2.last_opponent_board, [other_player_memory])
        self.assertEqual(remembered_enemy.atk, 3)
        self.assertEqual(remembered_enemy.max_health, 10)
        self.assertEqual(remembered_enemy.health, 10)
        self.assertEqual(remembered_self.atk, 4)
        self.assertEqual(remembered_self.max_health, 12)
        self.assertEqual(remembered_self.health, 12)
        self.assertEqual(other_player_memory.atk, 5)

    def test_player_snapshot_removes_branch_created_combat_board_memory(self):
        self.assertFalse(hasattr(self.p1, "last_opponent_board"))
        self.assertFalse(hasattr(self.p1, "last_combat_board"))
        self.assertFalse(hasattr(self.p2, "last_opponent_board"))
        self.assertFalse(hasattr(self.p2, "last_combat_board"))

        snapshot = self.game.snapshot_player_state(self.p1)

        branch_memory = self._minion(player=self.p2, atk=6, health=7)
        self.p1.last_opponent_board = [branch_memory]
        self.p1.last_combat_board = [branch_memory]
        self.p2.last_opponent_board = [branch_memory]
        self.p2.last_combat_board = [branch_memory]

        self.game.restore_player_state(self.p1, snapshot)

        self.assertFalse(hasattr(self.p1, "last_opponent_board"))
        self.assertFalse(hasattr(self.p1, "last_combat_board"))
        self.assertFalse(hasattr(self.p2, "last_opponent_board"))
        self.assertFalse(hasattr(self.p2, "last_combat_board"))
        self.assertNotIn(branch_memory, self.p2.board)

    def test_player_snapshot_restores_owned_reaction_and_reward_zones(self):
        secret = self.game.create_spell("BG_SECRET_OBJECTION")
        self.game.put_secret(self.p1, secret)
        trinket = self.game.card_db.create_trinket("EXAMPLE_TRINKET", game=self.game)
        trinket.controller = self.p1
        self.p1.trinkets.append(trinket)
        quest = self.game.card_db.create_quest("EXAMPLE_QUEST", game=self.game)
        quest.controller = self.p1
        self.p1.active_quest = quest
        reward = self.game.card_db.create_quest_reward("EXAMPLE_QUEST_REWARD", game=self.game)
        reward.controller = self.p1
        self.p1.rewards.append(reward)
        self.p1._buddy_card_id = "EXAMPLE_VANILLA"
        self.p1._buddy_meter = 75
        self.p1._buddy_obtained = False

        snapshot = self.game.snapshot_player_state(self.p1)

        self.p1.secrets.clear()
        self.p1.trinkets.clear()
        self.p1.active_quest = None
        self.p1.rewards.clear()
        self.p1._buddy_card_id = None
        self.p1._buddy_meter = 0
        self.p1._buddy_obtained = True
        secret.controller = self.p2
        trinket.set_tag(GameTag.IMPROVE_COUNTER, 99)
        quest.progress = quest.target

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.p1.secrets, [secret])
        self.assertIs(secret.controller, self.p1)
        self.assertEqual(secret.zone, Zone.SECRET)
        self.assertEqual(self.p1.trinkets, [trinket])
        self.assertIs(trinket.controller, self.p1)
        self.assertEqual(trinket.get_tag(GameTag.IMPROVE_COUNTER, 0), 0)
        self.assertIs(self.p1.active_quest, quest)
        self.assertEqual(quest.progress, 0)
        self.assertEqual(self.p1.rewards, [reward])
        self.assertIs(reward.controller, self.p1)
        self.assertEqual(self.p1._buddy_card_id, "EXAMPLE_VANILLA")
        self.assertEqual(self.p1._buddy_meter, 75)
        self.assertFalse(self.p1._buddy_obtained)

    def test_player_snapshot_restores_entity_controller_for_existing_board_entity(self):
        minion = self._minion(player=self.p1, health=10)
        snapshot = self.game.snapshot_player_state(self.p1)

        minion.controller = self.p2

        self.game.restore_player_state(self.p1, snapshot)

        self.assertIs(minion.controller, self.p1)
        self.assertEqual(self.p1.board, [minion])

    def test_player_snapshot_restores_entity_runtime_attributes(self):
        minion = self._minion(player=self.p1)
        minion._branch_counter = {"casts": [1, 2]}
        snapshot = self.game.snapshot_player_state(self.p1)

        minion._branch_counter["casts"].append(3)
        minion._branch_only_state = True

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(minion._branch_counter, {"casts": [1, 2]})
        self.assertFalse(hasattr(minion, "_branch_only_state"))

    def test_player_snapshot_restores_active_anomaly_runtime_attributes(self):
        anomaly = self.game.card_db.create_anomaly("EXAMPLE_ANOMALY", game=self.game)
        anomaly._refresh_counts = {self.p1.entity_id: 1}
        self.game.active_anomaly = anomaly
        snapshot = self.game.snapshot_player_state(self.p1)

        anomaly._refresh_counts[self.p1.entity_id] = 9
        anomaly._branch_only_state = "leaked"

        self.game.restore_player_state(self.p1, snapshot)

        self.assertIs(self.game.active_anomaly, anomaly)
        self.assertEqual(anomaly._refresh_counts, {self.p1.entity_id: 1})
        self.assertFalse(hasattr(anomaly, "_branch_only_state"))

    def test_player_snapshot_restores_other_player_board_mutations(self):
        enemy = self._minion(player=self.p2, health=10)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.queue_action(Hit(enemy, 4))
        self.game.resolve_queue()
        self.assertEqual(enemy.health, 6)

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(enemy.health, 10)
        self.assertFalse(enemy.dead)
        self.assertEqual(self.p2.board, [enemy])

    def test_player_snapshot_restores_other_player_elimination_state(self):
        self.game.turn = 8
        self.p2.health = 5
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game._deal_player_damage(self.p2, 99)
        self.assertTrue(hasattr(self.p2, "_death_order"))

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.p2.health, 5)
        self.assertFalse(hasattr(self.p2, "_death_order"))
        self.assertFalse(hasattr(self.p2, "_death_turn"))
        self.assertEqual(self.game._death_counter, 0)

    def test_player_snapshot_restores_phase_and_combat_context(self):
        attacker = self._minion(player=self.p1)
        defender = self._minion(player=self.p2)
        self.p1.entity_id = 101
        self.p2.entity_id = 102
        self.game.turn = 4
        self.game.step = Step.COMBAT
        self.game.in_combat = True
        self.game.active_player = self.p1
        self.game._last_attack_target = defender
        self.game._last_defender = self.p2
        self.game._combat_pairs = [(self.p1, self.p2)]
        self.game._current_combat_opponents = {self.p1: self.p2}
        self.game.track_triple(self.p1, 3)
        self.game.track_tavern_upgrade(self.p1, 4)
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.turn = 99
        self.game.step = Step.RECRUIT
        self.game.in_combat = False
        self.game.active_player = self.p2
        self.game._last_attack_target = attacker
        self.game._last_defender = self.p1
        self.game._combat_pairs = []
        self.game._current_combat_opponents = {}
        self.game.track_triple(self.p2, 2)
        self.game.track_tavern_upgrade(self.p2, 2)

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.game.turn, 4)
        self.assertEqual(self.game.step, Step.COMBAT)
        self.assertTrue(self.game.in_combat)
        self.assertIs(self.game.active_player, self.p1)
        self.assertIs(self.game._last_attack_target, defender)
        self.assertIs(self.game._last_defender, self.p2)
        self.assertEqual(self.game._combat_pairs, [(self.p1, self.p2)])
        self.assertEqual(self.game._current_combat_opponents, {self.p1: self.p2})
        self.assertEqual(self.game.get_triples_by_tier(self.p1), {3: 1})
        self.assertEqual(self.game.get_triples_by_tier(self.p2), {})
        self.assertEqual(self.game.get_tavern_upgrade_turns(self.p1), {4: 4})
        self.assertEqual(self.game.get_tavern_upgrade_turns(self.p2), {})

    def test_player_snapshot_restores_game_runtime_logs_and_branch_only_attrs(self):
        self.game._combat_event_log = [{"event": "before"}]
        self.game._last_discovered_id = "EXAMPLE_VANILLA"
        self.game._policy_decision_traces = [{"decision": "before"}]
        self.game._policy_trace_truncated = 1
        self.game._auto_resolve_choices = False
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game._combat_event_log.append({"event": "branch"})
        self.game._last_discovered_id = "EXAMPLE_TAUNT"
        self.game._last_combat_winner = self.p2
        self.game._policy_decision_traces.append({"decision": "branch"})
        self.game._policy_trace_truncated = 9
        self.game._auto_resolve_choices = True

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.game._combat_event_log, [{"event": "before"}])
        self.assertEqual(self.game._last_discovered_id, "EXAMPLE_VANILLA")
        self.assertFalse(hasattr(self.game, "_last_combat_winner"))
        self.assertEqual(self.game._policy_decision_traces, [{"decision": "before"}])
        self.assertEqual(self.game._policy_trace_truncated, 1)
        self.assertFalse(self.game._auto_resolve_choices)

    def test_player_snapshot_restores_event_dispatch_runtime_state(self):
        self.game._event_depth = 2
        self.game._event_stack = ["OUTER_EVENT", "INNER_EVENT"]
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game._event_depth = 0
        self.game._event_stack = ["BRANCH_EVENT"]

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.game._event_depth, 2)
        self.assertEqual(self.game._event_stack, ["OUTER_EVENT", "INNER_EVENT"])

        self.game._event_stack.append("MUTATED_AFTER_RESTORE")
        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.game._event_stack, ["OUTER_EVENT", "INNER_EVENT"])

    def test_player_snapshot_removes_branch_created_event_dispatch_state(self):
        self.assertFalse(hasattr(self.game, "_event_depth"))
        self.assertFalse(hasattr(self.game, "_event_stack"))
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.broadcast("UNLISTENED_EVENT")

        self.assertEqual(self.game._event_depth, 0)
        self.assertEqual(self.game._event_stack, [])

        self.game.restore_player_state(self.p1, snapshot)

        self.assertFalse(hasattr(self.game, "_event_depth"))
        self.assertFalse(hasattr(self.game, "_event_stack"))

    def test_player_snapshot_restores_pending_choice_without_branch_leaks(self):
        source = self._minion(player=self.p1)
        chosen = []
        choice = PendingChoice(
            "minion",
            [("EXAMPLE_VANILLA", "Vanilla")],
            source,
            self.p1,
            lambda index: chosen.append(index),
        )
        self.game._pending_choice = choice
        snapshot = self.game.snapshot_player_state(self.p1)

        choice.options.append(("EXAMPLE_TAUNT", "Taunt"))
        choice.choice_type = "branch"
        choice.requires_hand_space = False
        choice.source = self.p2
        choice._branch_only_state = True

        self.game.restore_player_state(self.p1, snapshot)

        restored = self.game._pending_choice
        self.assertIsNot(restored, choice)
        self.assertEqual(restored.choice_type, "minion")
        self.assertEqual(restored.options, [("EXAMPLE_VANILLA", "Vanilla")])
        self.assertIs(restored.source, source)
        self.assertIs(restored.player, self.p1)
        self.assertTrue(restored.requires_hand_space)
        self.assertFalse(hasattr(restored, "_branch_only_state"))

        restored.resolve(0, self.game)
        self.assertEqual(chosen, [0])

    def test_player_snapshot_restores_delayed_simultaneous_combat_state(self):
        venom_source = self._minion(player=self.p1)
        target = self._minion(player=self.p2)
        self.game._simultaneous_depth = 1
        self.game._pending_venomous_hits = [(venom_source, target)]
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game._simultaneous_depth = 0
        self.game._pending_venomous_hits = []

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.game._simultaneous_depth, 1)
        self.assertEqual(self.game._pending_venomous_hits, [(venom_source, target)])

    def test_player_snapshot_restores_combat_logs_and_logged_entity_state(self):
        dead = self._minion(player=self.p1, atk=2, health=3)
        summoned = self._minion(player=self.p1, atk=4, health=5)
        self.game._combat_death_log = [dead]
        self.game._combat_summon_log = [summoned]
        snapshot = self.game.snapshot_player_state(self.p1)

        extra_dead = self._minion(player=self.p1)
        extra_summoned = self._minion(player=self.p1)
        self.game._combat_death_log.append(extra_dead)
        self.game._combat_summon_log.append(extra_summoned)
        dead.set_tag(GameTag.BASE_ATK, 99)
        dead.set_tag(GameTag.BASE_HEALTH, 99)
        dead.set_tag(GameTag.HEALTH, 99)
        summoned.set_tag(GameTag.BASE_ATK, 88)
        summoned.set_tag(GameTag.BASE_HEALTH, 88)
        summoned.set_tag(GameTag.HEALTH, 88)

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.game._combat_death_log, [dead])
        self.assertEqual(self.game._combat_summon_log, [summoned])
        self.assertEqual(dead.atk, 2)
        self.assertEqual(dead.max_health, 3)
        self.assertEqual(dead.health, 3)
        self.assertEqual(summoned.atk, 4)
        self.assertEqual(summoned.max_health, 5)
        self.assertEqual(summoned.health, 5)

    def test_player_snapshot_restores_shared_pool_state_after_refresh(self):
        self.game.init_pool()
        self.p1.tavern_tier = 3
        before_pool = self._shared_pool_state()
        snapshot = self.game.snapshot_player_state(self.p1)

        self.game.refresh_tavern(self.p1)
        first_tavern_ids = [card.get_tag(GameTag.CARD_ID) for card in self.p1.tavern]
        first_pool_after = self._shared_pool_state()

        self.game.restore_player_state(self.p1, snapshot)

        self.assertEqual(self.p1.tavern, [])
        self.assertEqual(self._shared_pool_state(), before_pool)

        self.game.refresh_tavern(self.p1)
        second_tavern_ids = [card.get_tag(GameTag.CARD_ID) for card in self.p1.tavern]

        self.assertEqual(second_tavern_ids, first_tavern_ids)
        self.assertEqual(self._shared_pool_state(), first_pool_after)


class TestDeathOrderingAndTransform(MechanicEdgeCaseTestCase):
    def test_original_board_listeners_do_not_fire_from_combat_clone_events(self):
        original = self._minion(player=self.p1, atk=2, health=10)
        enemy = self._minion(player=self.p2, atk=1, health=10)
        self.game.register_listener(
            original,
            EventListener("DAMAGE", Buff(original, atk=5)),
        )

        self.game._run_combat(self.p1, self.p2)

        self.assertEqual(self.p1.board, [original])
        self.assertEqual(self.p2.board, [enemy])
        self.assertEqual(original.atk, 2)

        self.game.broadcast("DAMAGE", enemy, 1, None)
        self.assertEqual(original.atk, 7)

    def test_combat_only_minion_listeners_are_removed_after_board_restore(self):
        original = self._minion(player=self.p1, atk=2, health=10)
        self._minion(player=self.p2, atk=1, health=10)
        registered = []

        class RegisterCombatCloneListener(Action):
            def do(self, source, game, target=None):
                clone = target.board[0]
                listener = EventListener("DAMAGE", Buff(clone, atk=5))
                game.register_listener(clone, listener)
                registered.append((clone, listener))

        player_listener = EventListener(
            "START_OF_COMBAT",
            RegisterCombatCloneListener(),
            condition=lambda player: player is self.p1,
        )
        self.game.register_listener(self.p1, player_listener)

        self.game._run_combat(self.p1, self.p2)

        self.assertEqual(self.p1.board, [original])
        self.assertEqual(len(registered), 1)
        clone, clone_listener = registered[0]
        self.assertIsNot(clone, original)
        self.assertIn((self.p1, player_listener), self.game._event_listeners)
        self.assertNotIn((clone, clone_listener), self.game._event_listeners)

    def test_combat_only_pending_choice_is_discarded_after_board_restore(self):
        original = self._minion(player=self.p1, atk=2, health=10)
        self._minion(player=self.p2, atk=1, health=10)
        self.game._auto_resolve_choices = False
        created_choices = []
        player = self.p1

        class CreateCombatCloneChoice(Action):
            def do(self, source, game, target=None):
                clone = target.board[0]
                choice = PendingChoice(
                    "minion",
                    [("EXAMPLE_VANILLA", "Vanilla")],
                    clone,
                    player,
                    lambda index: created_choices.append((clone, index)),
                )
                game._pending_choice = choice
                created_choices.append(choice)

        self.game.register_listener(
            self.p1,
            EventListener(
                "START_OF_COMBAT",
                CreateCombatCloneChoice(),
                condition=lambda player: player is self.p1,
            ),
        )

        self.game._run_combat(self.p1, self.p2)

        self.assertEqual(self.p1.board, [original])
        self.assertIsNone(self.game._pending_choice)
        self.assertEqual(len(created_choices), 1)
        self.assertIsNot(created_choices[0].source, original)

    def test_combat_phase_death_log_accumulates_all_pair_combats(self):
        p3 = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        p4 = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players = [self.p1, self.p2, p3, p4]
        for player in self.game.players:
            player.health = 30
        self.game._pair_combat_players = lambda alive: [(self.p1, self.p2), (p3, p4)]

        for player in self.game.players:
            self._minion(player=player, atk=10, health=1)

        captured = {}

        class CaptureEndCombatLog(Action):
            def do(self, source, game, target=None):
                captured["controllers"] = [
                    minion.controller for minion in game._combat_death_log
                ]

        self.game.register_listener(
            self.p1,
            EventListener("END_OF_COMBAT", CaptureEndCombatLog()),
        )

        self.game._start_combat_phase()

        self.assertEqual(len(captured["controllers"]), 4)
        self.assertEqual(
            set(captured["controllers"]),
            {self.p1, self.p2, p3, p4},
        )

    def test_recruit_death_does_not_pollute_combat_death_state(self):
        existing_dead = self.game.create_minion("EXAMPLE_VANILLA")
        existing_dead.controller = self.p1
        existing_dead.zone = Zone.REMOVED
        victim = self._minion(player=self.p1, atk=1, health=1)
        self.game._combat_death_log = [existing_dead]
        calls = []

        def capture_trinket_event(player, name, **kwargs):
            calls.append((player, name, kwargs.get("dead_minion")))

        self.game._dispatch_trinket_event = capture_trinket_event
        self.game.step = Step.RECRUIT
        self.game.in_combat = False

        self.game.queue_action(Destroy(victim))
        self.game.resolve_queue()

        self.assertEqual(self.game._combat_death_log, [existing_dead])
        self.assertEqual(calls, [])

    def test_combat_death_updates_combat_death_state(self):
        victim = self._minion(player=self.p1, atk=1, health=1)
        calls = []

        def capture_trinket_event(player, name, **kwargs):
            calls.append((player, name, kwargs.get("dead_minion")))

        self.game._dispatch_trinket_event = capture_trinket_event
        self.game.step = Step.COMBAT
        self.game.in_combat = True

        self.game.queue_action(Destroy(victim))
        self.game.resolve_queue()

        self.assertEqual(self.game._combat_death_log, [victim])
        self.assertEqual(
            calls,
            [(self.p1, "on_friendly_death_combat", victim)],
        )

    def test_ghost_combat_immediate_attack_targets_ghost_not_lobby_bystander(self):
        self._minion(player=self.p1, atk=4, health=20)
        bystander = self._minion(player=self.p2, atk=0, health=20)
        ghost = self.game.create_minion("EXAMPLE_VANILLA")
        ghost.controller = None
        ghost.set_tag(GameTag.BASE_ATK, 0)
        ghost.set_tag(GameTag.ATK, 0)
        ghost.set_tag(GameTag.BASE_HEALTH, 20)
        ghost.set_tag(GameTag.HEALTH, 20)

        class QueueImmediateAttack(Action):
            def do(self, source, game, target=None):
                game.queue_action(AttackImmediately(target.board[0]))

        self.game.register_listener(
            self.p1,
            EventListener(
                "START_OF_COMBAT",
                QueueImmediateAttack(),
                condition=lambda player: player is self.p1,
            ),
        )

        self.game._run_ghost_combat(self.p1, [ghost])

        self.assertEqual(bystander.health, 20)
        self.assertLess(ghost.health, 20)

    def test_aoe_death_keeps_dying_deathrattle_aura_for_same_wave(self):
        titus = self._minion("BG25_354", player=self.p1, health=3)
        deathrattle = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1, health=2)
        blaster = self._minion("BG_DAL_775", player=self.p1, health=1)

        self.game.queue_action(Destroy(blaster))
        self.game.resolve_queue()

        tokens = [
            m for m in self.p1.board
            if m.get_tag(GameTag.CARD_ID) == "EXAMPLE_TOKEN_1_1"
        ]
        self.assertEqual(len(tokens), 2)
        self.assertNotIn(titus, self.p1.board)
        self.assertNotIn(deathrattle, self.p1.board)

    def test_simultaneous_reborn_preserves_original_board_order(self):
        left = self._minion("EXAMPLE_REBORN", player=self.p1)
        middle = self._minion("EXAMPLE_REBORN", player=self.p1)
        right = self._minion("EXAMPLE_VANILLA", player=self.p1)
        left.set_tag(GameTag.REBORN_WITH_ENCHANTMENTS, True)
        middle.set_tag(GameTag.REBORN_WITH_ENCHANTMENTS, True)

        self.game.queue_action(Buff(left, atk=1))
        self.game.queue_action(Buff(middle, atk=4))
        self.game.resolve_queue()

        self.game.queue_action(Simultaneous(Destroy(left), Destroy(middle)))
        self.game.resolve_queue()

        self.assertEqual(len(self.p1.board), 3)
        self.assertEqual([m.atk for m in self.p1.board], [3, 6, right.atk])
        self.assertEqual([m.zone_position for m in self.p1.board], [0, 1, 2])
        self.assertTrue(all(m is not left and m is not middle for m in self.p1.board[:2]))

    def test_simultaneous_deathrattle_summons_fill_original_slots(self):
        left = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        right = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        for _ in range(5):
            self._minion("EXAMPLE_VANILLA", player=self.p1)

        self.game.queue_action(Simultaneous(Destroy(left), Destroy(right)))
        self.game.resolve_queue()

        card_ids = [m.get_tag(GameTag.CARD_ID) for m in self.p1.board]
        self.assertEqual(
            card_ids,
            ["EXAMPLE_TOKEN_1_1", "EXAMPLE_TOKEN_1_1"] + ["EXAMPLE_VANILLA"] * 5,
        )
        self.assertEqual([m.zone_position for m in self.p1.board], list(range(7)))

    def test_explicit_deathrattle_summon_reserves_slot_for_later_default_summon(self):
        left = self._minion("EXAMPLE_VANILLA", player=self.p1)
        right = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        for _ in range(5):
            self._minion("EXAMPLE_VANILLA", player=self.p1)

        def summon_at_source_slot(source, game):
            token = game.create_minion("EXAMPLE_TAUNT")
            return Summon(source.controller, token, position=source.zone_position)

        left._script_overrides["deathrattle"] = summon_at_source_slot
        left.set_tag(GameTag.DEATHRATTLE, True)

        self.game.queue_action(Simultaneous(Destroy(left), Destroy(right)))
        self.game.resolve_queue()

        card_ids = [m.get_tag(GameTag.CARD_ID) for m in self.p1.board]
        self.assertEqual(
            card_ids,
            ["EXAMPLE_TAUNT", "EXAMPLE_TOKEN_1_1"] + ["EXAMPLE_VANILLA"] * 5,
        )
        self.assertEqual([m.zone_position for m in self.p1.board], list(range(7)))

    def test_deathrattle_resolves_before_prequeued_sibling_summon(self):
        deathrattle = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        for _ in range(6):
            self._minion("EXAMPLE_VANILLA", player=self.p1)
        overflow = self._minion("EXAMPLE_TAUNT")

        self.game.queue_action(Destroy(deathrattle))
        self.game.queue_action(Summon(self.p1, overflow))
        self.game.resolve_queue()

        card_ids = [m.get_tag(GameTag.CARD_ID) for m in self.p1.board]
        self.assertEqual(card_ids, ["EXAMPLE_TOKEN_1_1"] + ["EXAMPLE_VANILLA"] * 6)
        self.assertNotIn(overflow, self.p1.board)
        self.assertIsNone(overflow.controller)
        self.assertEqual(overflow.zone, Zone.SETASIDE)

    def test_deathrattle_summon_follows_reborn_copy_from_same_source(self):
        source = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)
        source.set_tag(GameTag.REBORN, True)
        filler = self._minion("EXAMPLE_VANILLA", player=self.p1)

        self.game.queue_action(Destroy(source))
        self.game.resolve_queue()

        card_ids = [m.get_tag(GameTag.CARD_ID) for m in self.p1.board]
        self.assertEqual(
            card_ids,
            ["EXAMPLE_DEATHRATTLE", "EXAMPLE_TOKEN_1_1", "EXAMPLE_VANILLA"],
        )
        self.assertIsNot(self.p1.board[0], source)
        self.assertFalse(self.p1.board[0].reborn)
        self.assertIs(self.p1.board[2], filler)

    def test_existing_avenge_counts_simultaneous_deaths(self):
        avenge = self._minion("EXAMPLE_AVENGE", player=self.p1)
        first = self._minion("EXAMPLE_VANILLA", player=self.p1)
        second = self._minion("EXAMPLE_VANILLA", player=self.p1)

        self.game.queue_action(Simultaneous(Destroy(first), Destroy(second)))
        self.game.resolve_queue()

        self.assertIn(avenge, self.p1.board)
        self.assertEqual(avenge.get_tag(GameTag.AVENGE_COUNTER, 0), 2)

    def test_deathrattle_summoned_avenge_does_not_count_same_death_wave(self):
        source = self._minion("EXAMPLE_VANILLA", player=self.p1)
        other_dead = self._minion("EXAMPLE_VANILLA", player=self.p1)

        def summon_avenge(source_minion, game):
            avenge = game.create_minion("EXAMPLE_AVENGE")
            return Summon(source_minion.controller, avenge)

        source._script_overrides["deathrattle"] = summon_avenge
        source.set_tag(GameTag.DEATHRATTLE, True)

        self.game.queue_action(Simultaneous(Destroy(source), Destroy(other_dead)))
        self.game.resolve_queue()

        summoned_avenge = [
            minion for minion in self.p1.board
            if minion.get_tag(GameTag.CARD_ID) == "EXAMPLE_AVENGE"
        ]
        self.assertEqual(len(summoned_avenge), 1)
        self.assertEqual(summoned_avenge[0].get_tag(GameTag.AVENGE_COUNTER, 0), 0)

    def test_transforming_away_deathrattle_does_not_leave_old_death_trigger(self):
        original = self._minion("EXAMPLE_DEATHRATTLE", player=self.p1)

        self.game.queue_action(Transform(original, "EXAMPLE_VANILLA"))
        self.game.resolve_queue()
        transformed = self.p1.board[0]

        self.game.queue_action(Destroy(transformed))
        self.game.resolve_queue()

        token_ids = [m.get_tag(GameTag.CARD_ID) for m in self.p1.board]
        self.assertNotIn("EXAMPLE_TOKEN_1_1", token_ids)
        self.assertEqual(original.zone, Zone.REMOVED)

    def test_transforming_into_deathrattle_uses_new_minion_death_trigger(self):
        original = self._minion("EXAMPLE_VANILLA", player=self.p1)

        self.game.queue_action(Transform(original, "EXAMPLE_DEATHRATTLE"))
        self.game.resolve_queue()
        transformed = self.p1.board[0]

        self.game.queue_action(Destroy(transformed))
        self.game.resolve_queue()

        token_ids = [m.get_tag(GameTag.CARD_ID) for m in self.p1.board]
        self.assertEqual(token_ids.count("EXAMPLE_TOKEN_1_1"), 1)
        self.assertEqual(original.zone, Zone.REMOVED)

    def test_transform_discover_resolves_with_full_hand(self):
        from hsrl.cards.spells.scripts import _DiscoverTransformTier6SetStats

        self.game._auto_resolve_choices = False
        original = self._minion("EXAMPLE_VANILLA", player=self.p1)
        self._fill_hand(self.p1)

        self.game.queue_action(
            _DiscoverTransformTier6SetStats(self.p1, original),
            source=original,
        )
        self.game.resolve_queue()

        choice = self.game._pending_choice
        self.assertIsNotNone(choice)
        self.assertFalse(choice.requires_hand_space)
        chosen_id = choice.options[0][0]

        self.game.resolve_pending_choice(0)

        transformed = self.p1.board[0]
        self.assertEqual(len(self.p1.hand), MAX_HAND_SIZE)
        self.assertEqual(transformed.get_tag(GameTag.CARD_ID), chosen_id)
        self.assertEqual(transformed.atk, 30)
        self.assertEqual(transformed.max_health, 30)
        self.assertEqual(transformed.health, 30)
        self.assertEqual(original.zone, Zone.REMOVED)


class TestLifestealOverkillPrevention(MechanicEdgeCaseTestCase):
    def _capture_events(self, event_name):
        captured = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name == event_name:
                captured.append(args)
            return original_broadcast(name, *args)

        self.game.broadcast = capture
        return captured

    def test_lifesteal_heals_actual_damage_and_overkill_emits_excess(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        source.set_tag(GameTag.LIFESTEAL, True)
        source.set_tag(GameTag.OVERKILL, True)
        target = self._minion(player=self.p2, health=5)
        self.p1.health = 20
        overkills = self._capture_events("OVERKILL")

        self.game.queue_action(Hit(target, 7, source=source))
        self.game.resolve_queue()

        self.assertTrue(target.dead)
        self.assertEqual(self.p1.health, 25)
        self.assertEqual(len(overkills), 1)
        self.assertIs(overkills[0][0], source)
        self.assertIs(overkills[0][1], target)
        self.assertEqual(overkills[0][2], 2)

    def test_lifesteal_is_capped_by_controller_max_health(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        source.set_tag(GameTag.LIFESTEAL, True)
        target = self._minion(player=self.p2, health=5)
        self.p1.health = 28

        self.game.queue_action(Hit(target, 7, source=source))
        self.game.resolve_queue()

        self.assertEqual(self.p1.health, 30)

    def test_divine_shield_prevents_lifesteal_and_overkill(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        source.set_tag(GameTag.LIFESTEAL, True)
        source.set_tag(GameTag.OVERKILL, True)
        target = self._minion(player=self.p2, health=5)
        target.set_tag(GameTag.DIVINE_SHIELD, True)
        target.set_tag(GameTag.DIVINE_SHIELD_INTACT, True)
        self.p1.health = 20
        overkills = self._capture_events("OVERKILL")

        self.game.queue_action(Hit(target, 7, source=source))
        self.game.resolve_queue()

        self.assertFalse(target.dead)
        self.assertEqual(target.health, 5)
        self.assertFalse(target.divine_shield)
        self.assertEqual(self.p1.health, 20)
        self.assertEqual(overkills, [])

    def test_divine_shield_hit_emits_after_hit_with_zero_damage(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        target = self._minion(player=self.p2, health=5)
        target.set_tag(GameTag.DIVINE_SHIELD, True)
        target.set_tag(GameTag.DIVINE_SHIELD_INTACT, True)
        events = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name in ("DAMAGE", "AFTER_HIT"):
                events.append((name, args))
            return original_broadcast(name, *args)

        self.game.broadcast = capture

        self.game.queue_action(Hit(target, 7, source=source))
        self.game.resolve_queue()

        self.assertNotIn("DAMAGE", [name for name, _args in events])
        self.assertIn(("AFTER_HIT", (target, 0, source)), events)

    def test_zero_damage_hit_does_not_pop_divine_shield_or_emit_hit_events(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        target = self._minion(player=self.p2, health=5)
        target.set_tag(GameTag.DIVINE_SHIELD, True)
        target.set_tag(GameTag.DIVINE_SHIELD_INTACT, True)
        events = []
        original_broadcast = self.game.broadcast

        def capture(name, *args):
            if name in ("BEFORE_HIT", "DIVINE_SHIELD_LOST", "AFTER_HIT", "DAMAGE"):
                events.append((name, args))
            return original_broadcast(name, *args)

        self.game.broadcast = capture

        self.game.queue_action(Hit(target, 0, source=source))
        self.game.resolve_queue()

        self.assertTrue(target.divine_shield)
        self.assertEqual(target.health, 5)
        self.assertEqual(events, [])

    def test_negative_damage_hit_does_not_heal_or_pop_divine_shield(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        target = self._minion(player=self.p2, health=5)
        target.set_tag(GameTag.DIVINE_SHIELD, True)
        target.set_tag(GameTag.DIVINE_SHIELD_INTACT, True)

        self.game.queue_action(Hit(target, -3, source=source))
        self.game.resolve_queue()

        self.assertTrue(target.divine_shield)
        self.assertEqual(target.health, 5)
        self.assertFalse(target.dead)

    def test_immune_prevents_lifesteal_and_overkill(self):
        source = self._minion(player=self.p1, atk=7, health=10)
        source.set_tag(GameTag.LIFESTEAL, True)
        source.set_tag(GameTag.OVERKILL, True)
        target = self._minion(player=self.p2, health=5)
        target.set_tag(GameTag.IMMUNE, True)
        self.p1.health = 20
        overkills = self._capture_events("OVERKILL")

        self.game.queue_action(Hit(target, 7, source=source))
        self.game.resolve_queue()

        self.assertFalse(target.dead)
        self.assertEqual(target.health, 5)
        self.assertEqual(self.p1.health, 20)
        self.assertEqual(overkills, [])


if __name__ == "__main__":
    unittest.main()
