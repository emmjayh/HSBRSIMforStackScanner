"""Self-play training harness tests."""

import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from hsrl.agents.strategic_policy import DEFAULT_POLICY_WEIGHTS
from tools.train_self_play import (
    choose_validation_promotion,
    evaluate_candidate,
    load_real_hero_pool,
    mutate_weights,
)


class TestSelfPlayTraining(unittest.TestCase):
    def test_mutate_weights_preserves_policy_keys(self):
        import random

        mutated = mutate_weights(
            DEFAULT_POLICY_WEIGHTS,
            random.Random(1),
            mutation_scale=0.2,
        )

        self.assertEqual(set(mutated), set(DEFAULT_POLICY_WEIGHTS))
        self.assertTrue(all(value > 0 for value in mutated.values()))
        self.assertNotEqual(mutated, DEFAULT_POLICY_WEIGHTS)

    def test_tiny_candidate_evaluation_runs(self):
        hero_pool = load_real_hero_pool()

        result = evaluate_candidate(
            generation=0,
            candidate_index=0,
            candidate_weights=DEFAULT_POLICY_WEIGHTS,
            champion_weights=DEFAULT_POLICY_WEIGHTS,
            hero_pool=hero_pool,
            games=1,
            seed=123456,
            max_turns=3,
            apply_anomaly=False,
            game_timeout_seconds=0,
        )

        self.assertEqual(result.games, 1)
        self.assertEqual(result.failed, 0)
        self.assertEqual(result.succeeded, 1)
        self.assertEqual(len(result.placements), 1)
        self.assertGreaterEqual(result.placements[0], 1)
        self.assertLessEqual(result.placements[0], 8)

    def test_validation_promotion_rejects_failed_challenger(self):
        should_promote, reason, margin = choose_validation_promotion(
            challenger={"succeeded": 0, "failed": 2, "fitness": -12.0},
            incumbent={"succeeded": 2, "failed": 0, "fitness": 0.5},
            games=2,
            min_delta=0.0,
        )

        self.assertFalse(should_promote)
        self.assertEqual(reason, "challenger_validation_failed")
        self.assertLess(margin, 0)

    def test_validation_promotion_requires_margin_against_complete_incumbent(self):
        should_promote, reason, margin = choose_validation_promotion(
            challenger={"succeeded": 2, "failed": 0, "fitness": 0.51},
            incumbent={"succeeded": 2, "failed": 0, "fitness": 0.5},
            games=2,
            min_delta=0.02,
        )

        self.assertFalse(should_promote)
        self.assertEqual(reason, "challenger_did_not_clear_incumbent")
        self.assertAlmostEqual(margin, 0.01)

    def test_validation_promotion_can_replace_failed_incumbent(self):
        should_promote, reason, margin = choose_validation_promotion(
            challenger={"succeeded": 2, "failed": 0, "fitness": 0.1},
            incumbent={"succeeded": 0, "failed": 2, "fitness": -12.0},
            games=2,
            min_delta=1.0,
        )

        self.assertTrue(should_promote)
        self.assertEqual(reason, "validated_challenger")
        self.assertGreater(margin, 0)


if __name__ == "__main__":
    unittest.main()
