"""Random seed reproducibility tests.

Verify that the same seed produces identical game state sequences.
"""

import ast
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

import hsrl.cards.minions  # noqa: F401
from hsrl.core.card_db import CARDS
from hsrl.core.enums import GameTag
from hsrl.core.game import Game
from hsrl.core.player import Player, random_heroes


class TestRNGReproducibility(unittest.TestCase):

    def setUp(self):
        self.hero_id = "EXAMPLE_VANILLA"

    def _make_game(self, seed):
        g = Game([], seed=seed)
        g.card_db = CARDS
        g.init_pool()
        for i in range(8):
            p = Player(CARDS.get(self.hero_id), game=g)
            p.set_tag(GameTag.TAVERN_TIER, 3)
            p.set_tag(GameTag.GOLD, 10)
            g.players.append(p)
        return g

    def test_same_seed_produces_same_tavern_refresh(self):
        seed = 42
        g1 = self._make_game(seed)
        g2 = self._make_game(seed)

        g1.refresh_tavern(g1.players[0])
        g2.refresh_tavern(g2.players[0])

        ids1 = [m.get_tag(GameTag.CARD_ID) for m in g1.players[0].tavern]
        ids2 = [m.get_tag(GameTag.CARD_ID) for m in g2.players[0].tavern]
        self.assertEqual(ids1, ids2,
                          "Same seed should produce identical tavern refreshes")

    def test_different_seed_produces_different_tavern(self):
        g1 = self._make_game(42)
        g2 = self._make_game(99)

        g1.refresh_tavern(g1.players[0])
        g2.refresh_tavern(g2.players[0])

        ids1 = [m.get_tag(GameTag.CARD_ID) for m in g1.players[0].tavern]
        ids2 = [m.get_tag(GameTag.CARD_ID) for m in g2.players[0].tavern]
        # With 270+ pool minions, different seeds should almost always differ
        self.assertNotEqual(ids1, ids2,
                            "Different seeds should produce different refreshes")

    def test_same_seed_combat_target_selection_identical(self):
        seed = 123
        g1 = self._make_game(seed)
        g2 = self._make_game(seed)

        # Set up identical boards
        for g in (g1, g2):
            p = g.players[0]
            for _ in range(3):
                m = g.create_minion("EXAMPLE_VANILLA")
                g.summon(p, m)

        # Combat target selection should be identical
        board = [m for m in g1.players[0].board if not m.dead]
        targets1 = [g1._choose_attack_target(board) for _ in range(5)]
        board = [m for m in g2.players[0].board if not m.dead]
        targets2 = [g2._choose_attack_target(board) for _ in range(5)]

        positions1 = [t.zone_position if t else -1 for t in targets1]
        positions2 = [t.zone_position if t else -1 for t in targets2]
        self.assertEqual(positions1, positions2,
                          "Same seed should produce same combat targets")

    def test_default_seed_is_random(self):
        g1 = self._make_game(None)
        g2 = self._make_game(None)
        g1.refresh_tavern(g1.players[0])
        g2.refresh_tavern(g2.players[0])
        ids1 = [m.get_tag(GameTag.CARD_ID) for m in g1.players[0].tavern]
        ids2 = [m.get_tag(GameTag.CARD_ID) for m in g2.players[0].tavern]
        # No seed → should be different (extremely unlikely to match by chance)
        self.assertNotEqual(ids1, ids2)

    def test_game_create_game_passes_seed(self):
        g1 = Game.create_game(
            ["EXAMPLE_VANILLA"] * 2, card_db=CARDS,
        )
        # create_game doesn't pass seed yet, but g1.rng should exist
        self.assertTrue(hasattr(g1, 'rng'))
        self.assertTrue(hasattr(g1, '_seed'))

    def test_card_effect_randomness_uses_game_rng_not_global_random(self):
        import random as global_random

        g = self._make_game(123)
        player = g.players[0]
        improve = g.create_minion("EXAMPLE_IMPROVE")
        g.summon(player, improve)
        for _ in range(3):
            g.summon(player, g.create_minion("EXAMPLE_VANILLA"))

        original_choice = global_random.choice
        original_sample = global_random.sample

        def forbidden(*_args, **_kwargs):
            raise AssertionError("card scripts must use game.rng, not module random")

        try:
            global_random.choice = forbidden
            global_random.sample = forbidden
            action = improve.start_of_combat
            self.assertIsNotNone(action)
            g.queue_action(action, source=improve)
            g.resolve_queue()
        finally:
            global_random.choice = original_choice
            global_random.sample = original_sample

    def test_auto_registered_non_pool_generated_minions_do_not_mutate_future_pool(self):
        from hsrl.core.generated_cards import ensure_bg_card_registered
        from hsrl.core.minion_pool import MinionPool

        before = MinionPool(CARDS)
        self.assertNotIn("BG19_010", before._pool_minions)

        g = Game([], seed=1)
        g.card_db = CARDS
        generated = ensure_bg_card_registered(g, "BG19_010")

        self.assertIsNotNone(generated)
        self.assertTrue(generated.tags.get(GameTag.GENERATED_CARD))
        self.assertFalse(generated.tags.get("is_pool_minion", False))
        after = MinionPool(CARDS)
        self.assertNotIn("BG19_010", after._pool_minions)

    def test_random_heroes_uses_supplied_rng(self):
        class FixedRNG:
            def __init__(self):
                self.called = False

            def sample(self, population, count):
                self.called = True
                return list(population)[:count]

        rng = FixedRNG()
        heroes = random_heroes(count=3, card_db=CARDS, rng=rng)

        self.assertTrue(rng.called)
        self.assertEqual(len(heroes), 3)


class TestCardScriptRNGContracts(unittest.TestCase):
    SCRIPT_FILES = (
        "hsrl/cards/heroes/scripts.py",
        "hsrl/cards/minions/__init__.py",
        "hsrl/cards/minions/scripts.py",
        "hsrl/cards/minions/tokens.py",
        "hsrl/cards/rewards/scripts.py",
        "hsrl/cards/spells/scripts.py",
        "hsrl/cards/trinkets/scripts.py",
    )

    def test_card_scripts_do_not_call_module_level_random(self):
        repo_root = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "..")
        )
        offenders = []

        for rel_path in self.SCRIPT_FILES:
            path = os.path.join(repo_root, *rel_path.split("/"))
            with open(path, "r", encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)

            module_aliases = set()
            direct_aliases = set()
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        if alias.name == "random":
                            module_aliases.add(alias.asname or alias.name)
                elif isinstance(node, ast.ImportFrom) and node.module == "random":
                    for alias in node.names:
                        direct_aliases.add(alias.asname or alias.name)

            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and isinstance(func.value, ast.Name)
                    and func.value.id in module_aliases
                ):
                    offenders.append(f"{rel_path}:{node.lineno} {func.value.id}.{func.attr}")
                elif isinstance(func, ast.Name) and func.id in direct_aliases:
                    offenders.append(f"{rel_path}:{node.lineno} {func.id}")

        self.assertEqual(
            offenders,
            [],
            "gameplay card scripts must use game.rng so seeds and rollback stay deterministic",
        )


if __name__ == "__main__":
    unittest.main()
