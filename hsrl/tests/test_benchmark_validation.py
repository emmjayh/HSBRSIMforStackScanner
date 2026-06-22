"""Runtime benchmark validation diagnostics."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.anomalies  # noqa: F401 - register anomaly scripts
import hsrl.cards.heroes  # noqa: F401 - register hero scripts
import hsrl.cards.minions  # noqa: F401 - register minion scripts
import hsrl.cards.rewards  # noqa: F401 - register reward scripts
import hsrl.cards.spells  # noqa: F401 - register spell scripts
import hsrl.cards.trinkets  # noqa: F401 - register trinket scripts
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag, Zone
from hsrl.core.events import TAVERN_REFRESH
from hsrl.core.game import Game
from hsrl.core.invariants import validate_game_integrity
from hsrl.core.player import Player
from tools.run_benchmark import BenchmarkValidationError, _validate_benchmark_game


class TestBenchmarkValidationDiagnostics(unittest.TestCase):
    def _corrupt_game(self):
        game = Game([], seed=7)
        game.card_db = CARDS
        player = Player(CARDS.get("EXAMPLE_HERO"), game=game)
        player.entity_id = 1
        game.players = [player]

        minion = game.create_minion("EXAMPLE_VANILLA")
        minion.controller = player
        minion.zone = Zone.PLAY
        minion.zone_position = 0
        minion.set_tag(GameTag.HEALTH, minion.max_health)
        player.board.append(minion)
        player.hand.append(minion)
        return game

    def test_validation_failure_writes_diagnostic_bundle(self):
        game = self._corrupt_game()
        with tempfile.TemporaryDirectory() as tmpdir:
            with self.assertRaises(BenchmarkValidationError) as raised:
                _validate_benchmark_game(
                    game,
                    seed=123,
                    hero_ids=["EXAMPLE_HERO"],
                    mode="end",
                    phase="unit_test",
                    failures_dir=Path(tmpdir),
                    max_failure_files=5,
                )

            failure_path = raised.exception.failure_path
            self.assertIsNotNone(failure_path)
            self.assertTrue(failure_path.exists())
            payload = json.loads(failure_path.read_text(encoding="utf-8"))
            self.assertEqual(payload["seed"], 123)
            self.assertEqual(payload["validation"]["phase"], "unit_test")
            self.assertTrue(payload["validation"]["errors"])
            self.assertEqual(payload["players"][0]["zones"]["board"][0]["card_id"], "EXAMPLE_VANILLA")

    def test_tavern_refresh_event_normalizes_listener_tavern_entities(self):
        game = Game([], seed=9)
        game.card_db = CARDS
        player = Player(CARDS.get("EXAMPLE_HERO"), game=game)
        player.entity_id = 1
        game.players = [player]

        minion = game.create_minion("EXAMPLE_VANILLA")
        minion.controller = None
        minion.zone = Zone.TAVERN
        minion.set_tag(GameTag.ZONE_POSITION, 4)
        player.tavern.append(minion)

        game.broadcast(TAVERN_REFRESH, player)

        self.assertIs(minion.controller, player)
        self.assertEqual(minion.zone, Zone.TAVERN)
        self.assertEqual(minion.zone_position, 0)
        self.assertEqual(validate_game_integrity(game), [])

    def test_add_to_hand_renumbers_remaining_tavern_entities(self):
        game = Game([], seed=10)
        game.card_db = CARDS
        player = Player(CARDS.get("EXAMPLE_HERO"), game=game)
        player.entity_id = 1
        game.players = [player]

        tavern_cards = []
        for index in range(4):
            minion = game.create_minion("EXAMPLE_VANILLA")
            minion.controller = player
            minion.zone = Zone.TAVERN
            minion.set_tag(GameTag.ZONE_POSITION, index)
            player.tavern.append(minion)
            tavern_cards.append(minion)

        game.add_to_hand(player, tavern_cards[1])

        self.assertEqual([card.zone_position for card in player.tavern], [0, 1, 2])
        self.assertEqual(validate_game_integrity(game), [])

    def test_resolve_queue_normalizes_taverns_at_stable_boundary(self):
        game = Game([], seed=11)
        game.card_db = CARDS
        player = Player(CARDS.get("EXAMPLE_HERO"), game=game)
        player.entity_id = 1
        game.players = [player]

        minion = game.create_minion("EXAMPLE_VANILLA")
        minion.controller = None
        minion.zone = Zone.HAND
        minion.set_tag(GameTag.ZONE_POSITION, 5)
        player.tavern.append(minion)

        game.resolve_queue()

        self.assertIs(minion.controller, player)
        self.assertEqual(minion.zone, Zone.TAVERN)
        self.assertEqual(minion.zone_position, 0)
        self.assertEqual(validate_game_integrity(game), [])

    def test_resolve_queue_processes_dead_board_minions_at_stable_boundary(self):
        game = Game([], seed=12)
        game.card_db = CARDS
        player = Player(CARDS.get("EXAMPLE_HERO"), game=game)
        player.entity_id = 1
        game.players = [player]

        minion = game.create_minion("EXAMPLE_VANILLA")
        minion.controller = player
        minion.zone = Zone.PLAY
        minion.zone_position = 0
        minion.set_tag(GameTag.DEAD, True)
        minion.health = 0
        player.board.append(minion)

        game.resolve_queue()

        self.assertNotIn(minion, player.board)
        self.assertIn(minion, player.graveyard)
        self.assertEqual(validate_game_integrity(game), [])


if __name__ == "__main__":
    unittest.main()
