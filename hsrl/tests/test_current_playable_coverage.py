import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from hsrl.core.card_db import CARDS
from tools.audit_playable_coverage import (
    build_rows,
    load_playable_cards,
    load_registered_cards,
    summarize,
)


class TestCurrentPlayableCoverage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.playable = load_playable_cards()
        cls.registered = load_registered_cards()
        cls.rows = build_rows(cls.playable, cls.registered)
        cls.summary = summarize(cls.rows)

    def test_no_current_playable_registration_gaps(self):
        self.assertEqual(self.summary["missing_registration"], 0)

    def test_newly_covered_current_cards_have_scripts(self):
        scripted_ids = {
            "BG26_199",
            "BG28_633",
            "BG29_840",
            "BG29_841",
            "BG31_820",
            "BG32_846",
            "BG33_154",
            "BG33_155",
            "BG33_920",
            "BG33_923",
            "BGS_104",
            "BG26_813t",
            "BG28_509",
            "BG28_513",
            "BG28_609",
            "BG28_821",
            "BG28_843",
            "BG28_870",
            "BG28_871",
            "BG28_883",
            "BG28_885",
            "BG28_955",
            "BG31_884",
            "BG31_886",
            "BG31_890",
            "BG31_891",
            "BG31_895",
            "BG32_337",
            "BG32_814",
            "BG33_112",
            "BG33_112t",
            "BG33_248",
            "BG33_898",
            "BG34_Treasure_955",
            "BG35_895",
        }
        for card_id in sorted(scripted_ids):
            with self.subTest(card_id=card_id):
                card = CARDS.get(card_id)
                self.assertIsNotNone(card)
                self.assertIsNotNone(card.scripts)

    def test_keyword_only_shop_minions_are_not_effect_gaps(self):
        keyword_only = {
            "BG25_001",
            "BGS_119",
            "BG_BOT_911",
            "BG_GVG_085",
        }
        rows_by_id = {row["card_id"]: row for row in self.rows}
        for card_id in sorted(keyword_only):
            with self.subTest(card_id=card_id):
                row = rows_by_id[card_id]
                self.assertTrue(row["no_script_required"])
                self.assertTrue(row["behavior_covered"])
                self.assertFalse(row["missing_effect"])

    def test_no_shop_minion_effect_gaps_remain(self):
        shop_gaps = {
            row["card_id"]
            for row in self.rows
            if "shop_minion" in row["categories"] and row["missing_effect"]
        }
        self.assertEqual(shop_gaps, set())


if __name__ == "__main__":
    unittest.main()
