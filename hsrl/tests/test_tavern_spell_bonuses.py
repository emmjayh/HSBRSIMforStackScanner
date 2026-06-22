import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.minions  # noqa: F401 - register minions and examples
import hsrl.cards.spells  # noqa: F401 - register tavern spells
from hsrl.core.actions import Buff, BuffTavern
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Race, Zone
from hsrl.core.game import Game
from hsrl.core.player import Player


class TavernSpellBonusTestCase(unittest.TestCase):
    def setUp(self):
        self.game = Game([], seed=0)
        self.game.card_db = CARDS
        self.player = Player(CARDS.get("EXAMPLE_VANILLA"), game=self.game)
        self.game.players.append(self.player)

    def _minion(self, race=Race.BEAST):
        minion = self.game.create_minion("EXAMPLE_VANILLA")
        minion.set_tag(GameTag.RACE, race)
        return minion

    def _board_minion(self, race=Race.BEAST):
        minion = self._minion(race=race)
        minion.controller = self.player
        minion.zone = Zone.PLAY
        self.player.board.append(minion)
        return minion

    def _spell(self, card_id="EXAMPLE_TAVERN_SPELL_EFFECT"):
        spell = self.game.create_spell(card_id)
        spell.controller = self.player
        return spell

    def _play_minion(self, race=Race.BEAST):
        minion = self._minion(race=race)
        minion.controller = self.player
        minion.zone = Zone.HAND
        self.player.hand.append(minion)
        self.game.play_minion(self.player, minion)
        self.game.resolve_queue()
        return minion

    def _apply_spell_buff(self, target, spell=None, atk=1, health=1):
        spell = spell or self._spell()
        self.game.queue_action(Buff(target, atk=atk, health=health), source=spell)
        self.game.resolve_queue()


class TestTavernSpellBonusAction(TavernSpellBonusTestCase):
    def test_permanent_and_temporary_player_bonuses_apply_to_tavern_spell_buffs(self):
        target = self._board_minion()
        spell = self._spell()
        self.player.set_tag(GameTag.TAVERN_SPELL_ATK_BONUS, 2)
        self.player.set_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS, 3)
        self.player.set_tag(GameTag.TEMP_TAVERN_SPELL_ATK_BONUS, 1)
        self.player.set_tag(GameTag.TEMP_TAVERN_SPELL_HEALTH_BONUS, 1)

        self._apply_spell_buff(target, spell)

        self.assertEqual(target.atk, 2 + 1 + 2 + 1)
        self.assertEqual(target.health, 3 + 1 + 3 + 1)

    def test_non_tavern_spells_do_not_receive_tavern_spell_bonuses(self):
        target = self._board_minion()
        banana = self._spell("BANANA_SPELL")
        self.player.set_tag(GameTag.TAVERN_SPELL_ATK_BONUS, 9)
        self.player.set_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS, 9)

        self._apply_spell_buff(target, banana)

        self.assertEqual(target.atk, 2 + 1)
        self.assertEqual(target.health, 3 + 1)

    def test_tavern_spell_bonus_applies_to_tavern_buffs(self):
        spell = self._spell()
        self.player.set_tag(GameTag.TAVERN_SPELL_ATK_BONUS, 2)
        self.player.set_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS, 3)

        self.game.queue_action(BuffTavern(self.player, atk=1, health=1), source=spell)
        self.game.resolve_queue()

        buff = self.player.tavern_buffs[-1]
        self.assertEqual(buff.atk, 3)
        self.assertEqual(buff.health, 4)

    def test_shifting_tide_applies_tavern_spell_bonus_once_per_cast(self):
        target = self._board_minion()
        spell = self._spell("BG32_815")
        self.player.set_tag(GameTag.TAVERN_SPELL_ATK_BONUS, 10)
        self.player.set_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS, 3)
        self.game.in_combat = True

        self.game.queue_action(spell.on_play, source=spell)
        self.game.resolve_queue()

        self.assertEqual(target.atk, 2 + 2 + 10)
        self.assertEqual(target.max_health, 3 + 2 + 3)

    def test_shifting_tide_naga_repeats_base_stats_without_repeating_bonus(self):
        target = self._board_minion(race=Race.NAGA)
        spell = self._spell("BG32_815")
        self.player.set_tag(GameTag.TAVERN_SPELL_ATK_BONUS, 10)
        self.player.set_tag(GameTag.TAVERN_SPELL_HEALTH_BONUS, 3)
        self.game.in_combat = True

        self.game.queue_action(spell.on_play, source=spell)
        self.game.resolve_queue()

        self.assertEqual(target.atk, 2 + 4 + 10)
        self.assertEqual(target.max_health, 3 + 4 + 3)


class TestTidecallerProphet(TavernSpellBonusTestCase):
    def test_tidecaller_adds_live_tavern_spell_bonus(self):
        tidecaller = self.game.create_minion("BG35_895")
        self.game.summon(self.player, tidecaller)
        target = self._board_minion()

        self._apply_spell_buff(target)

        self.assertEqual(target.atk, 2 + 1 + 1)
        self.assertEqual(target.health, 3 + 1 + 1)

    def test_tidecaller_improves_after_two_murlocs(self):
        tidecaller = self.game.create_minion("BG35_895")
        self.game.summon(self.player, tidecaller)
        self.game.resolve_queue()
        self._play_minion(race=Race.MURLOC)
        self._play_minion(race=Race.MURLOC)

        self.assertEqual(tidecaller.get_tag(GameTag.IMPROVE_COUNTER, 0), 1)
        self.assertEqual(tidecaller.get_tag(GameTag.TIDE_CALLER_MURLOC_PROGRESS, 0), 0)

        target = self._board_minion()
        self._apply_spell_buff(target)

        self.assertEqual(target.atk, 2 + 1 + 2)
        self.assertEqual(target.health, 3 + 1 + 2)

    def test_tidecaller_counts_all_type_minions_as_murlocs_for_progress(self):
        tidecaller = self.game.create_minion("BG35_895")
        self.game.summon(self.player, tidecaller)
        self.game.resolve_queue()
        self._play_minion(race=Race.ALL)
        self._play_minion(race=Race.ALL)

        self.assertEqual(tidecaller.get_tag(GameTag.IMPROVE_COUNTER, 0), 1)
        self.assertEqual(tidecaller.get_tag(GameTag.TIDE_CALLER_MURLOC_PROGRESS, 0), 0)

    def test_tidecaller_bonus_disappears_when_it_leaves_play(self):
        tidecaller = self.game.create_minion("BG35_895")
        self.game.summon(self.player, tidecaller)
        self.game.remove_from_board(tidecaller)
        target = self._board_minion()

        self._apply_spell_buff(target)

        self.assertEqual(target.atk, 2 + 1)
        self.assertEqual(target.health, 3 + 1)


if __name__ == "__main__":
    unittest.main()
