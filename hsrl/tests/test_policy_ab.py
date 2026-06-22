"""Policy A/B evaluation tests."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from tools.evaluate_policy_ab import run_evaluation


class PolicyABTestCase(unittest.TestCase):
    def test_tiny_policy_ab_run_writes_summary_and_traces(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = Namespace(
                policy_a="strategic",
                policy_b="smart",
                label_a=None,
                label_b=None,
                weights_a=None,
                weights_b=None,
                games=1,
                seed_start=920000,
                max_turns=2,
                max_wall_seconds=0.0,
                game_timeout_seconds=0.0,
                checkpoint_every=0,
                apply_anomaly=False,
                mirror=False,
                trace_games=1,
                trace_limit=50,
                out_dir=Path(tmp),
            )

            summary = run_evaluation(args)

            self.assertEqual(summary["kind"], "policy_ab_evaluation")
            self.assertEqual(summary["totals"]["errors"], 0)
            self.assertEqual({row["label"] for row in summary["policies"]}, {"strategic", "smart"})
            self.assertTrue(summary["trace_samples"])
            for row in summary["policies"]:
                self.assertIn("largest_minions", row)
                self.assertIn("attack", row["largest_minions"])
                self.assertIn("health", row["largest_minions"])
                self.assertIn("stats", row["largest_minions"])
                self.assertTrue(row["largest_minions"]["stats"])
                largest = row["largest_minions"]["stats"][0]
                self.assertIn("seat", largest)
                self.assertIn("game_index", largest)
                self.assertIn("inspection", largest)
                self.assertIn("--seed", largest["inspection"]["command"])
                self.assertIn("--mirror-index", largest["inspection"]["command"])
            self.assertTrue((Path(tmp) / "summary.json").exists())
            self.assertTrue((Path(tmp) / "index.html").exists())


if __name__ == "__main__":
    unittest.main()
