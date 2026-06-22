from __future__ import annotations

import argparse
import csv
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

PLAYABLE_FILES = {
    "shop_minion": "bg_pool_minions.json",
    "shop_spell": "bg_pool_spells.json",
    "hero": "bg_heroes.json",
    "hero_power": "bg_hero_powers.json",
    "trinket": "bg_trinkets.json",
    "anomaly": "bg_anomalies.json",
    "quest_reward": "bg_quest_rewards.json",
    "tavern_spell": "bg_tavern_spells.json",
}

INACTIVE_PREFIXES = ("EXAMPLE_", "TOKEN_", "BGDUO_")

# Registration-layer active pool override until bg_trinkets.json generation
# learns the patch-specific removed-trinket list.
REMOVED_TRINKETS = {
    "BG30_MagicItem_433",
    "BG30_MagicItem_433t",
    "BG32_MagicItem_806",
    "BG32_MagicItem_954",
    "BG30_MagicItem_978",
    "BG32_MagicItem_417",
    "BG35_MagicItem_303",
    "BG35_MagicItem_849",
    "BG35_MagicItem_155",
    "BG30_MagicItem_548",
    "BG35_MagicItem_310",
    "BG30_MagicItem_986",
    "BG30_MagicItem_900t",
    "BG32_MagicItem_282",
}

KEYWORD_ONLY_WORDS = {
    "cleave",
    "divine",
    "magnetic",
    "poisonous",
    "reborn",
    "shield",
    "taunt",
    "venomous",
    "windfury",
    "x",
}


def is_keyword_only_text(text: str) -> bool:
    plain = re.sub(r"<[^>]+>", " ", text or "")
    plain = plain.replace("[x]", " ")
    words = {word.lower() for word in re.findall(r"[A-Za-z]+", plain)}
    return bool(words) and words <= KEYWORD_ONLY_WORDS


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def card_type_name(value: Any) -> str:
    mapping = {
        3: "HERO",
        4: "MINION",
        10: "HERO_POWER",
        40: "REWARD",
        42: "SPELL",
        43: "ANOMALY",
        44: "TRINKET",
    }
    try:
        return mapping.get(int(value), str(value))
    except (TypeError, ValueError):
        return str(value)


def load_playable_cards() -> dict[str, dict[str, Any]]:
    cards: dict[str, dict[str, Any]] = {}
    for category, filename in PLAYABLE_FILES.items():
        rows = load_json(DATA_DIR / filename)
        if not isinstance(rows, list):
            raise ValueError(f"{filename} must contain a JSON array")
        for row in rows:
            card_id = str(row.get("id", ""))
            if not card_id or card_id.startswith(INACTIVE_PREFIXES):
                continue
            if category == "trinket" and card_id in REMOVED_TRINKETS:
                continue
            item = cards.setdefault(
                card_id,
                {
                    "card_id": card_id,
                    "name": row.get("name", card_id),
                    "card_type": card_type_name(row.get("card_type")),
                    "tech_level": row.get("tech_level"),
                    "categories": [],
                    "source_files": [],
                    "text": row.get("text", ""),
                },
            )
            if category not in item["categories"]:
                item["categories"].append(category)
            if filename not in item["source_files"]:
                item["source_files"].append(filename)
            if not item.get("text") and row.get("text"):
                item["text"] = row.get("text", "")
    for item in cards.values():
        item["categories"].sort()
        item["source_files"].sort()
    return cards


def load_registered_cards() -> dict[str, Any]:
    import sys

    sys.path.insert(0, str(ROOT))
    from tools.run_benchmark import import_card_registries
    from hsrl.core.card_db import CARDS

    import_card_registries()
    return CARDS._cards


def classify_script(card: Any | None) -> tuple[bool, str]:
    if card is None or card.scripts is None:
        return False, ""
    return True, getattr(card.scripts, "__name__", str(card.scripts))


def build_rows(playable: dict[str, dict[str, Any]], registered: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for card_id, item in sorted(playable.items()):
        card = registered.get(card_id)
        scripted, script_class = classify_script(card)
        no_script_required = (
            card is not None
            and not scripted
            and "shop_minion" in item["categories"]
            and is_keyword_only_text(item.get("text", ""))
        )
        if card is None:
            coverage_status = "missing_registration"
        elif scripted:
            coverage_status = "scripted"
        elif no_script_required:
            coverage_status = "no_script_required_keyword"
        else:
            coverage_status = "missing_effect_script"
        rows.append(
            {
                "card_id": card_id,
                "name": item["name"],
                "categories": item["categories"],
                "category": ",".join(item["categories"]),
                "source_files": item["source_files"],
                "card_type": item["card_type"],
                "tech_level": item.get("tech_level"),
                "registered": card is not None,
                "registered_type": (
                    getattr(card.cardtype, "name", str(card.cardtype)) if card is not None else ""
                ),
                "scripted": scripted,
                "script_class": script_class,
                "no_script_required": no_script_required,
                "behavior_covered": scripted or no_script_required,
                "missing_effect": coverage_status == "missing_effect_script",
                "coverage_status": coverage_status,
                "text": item.get("text", ""),
            }
        )
    return rows


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_category: dict[str, dict[str, Any]] = {}
    for category in PLAYABLE_FILES:
        category_rows = [row for row in rows if category in row["categories"]]
        by_category[category] = {
            "total": len(category_rows),
            "registered": sum(1 for row in category_rows if row["registered"]),
            "scripted": sum(1 for row in category_rows if row["scripted"]),
            "no_script_required": sum(1 for row in category_rows if row["no_script_required"]),
            "behavior_covered": sum(1 for row in category_rows if row["behavior_covered"]),
            "missing_effect": sum(1 for row in category_rows if row["missing_effect"]),
            "missing_registration": sum(1 for row in category_rows if not row["registered"]),
            "registered_without_script": sum(
                1 for row in category_rows if row["registered"] and not row["scripted"]
            ),
        }

    registered = sum(1 for row in rows if row["registered"])
    scripted = sum(1 for row in rows if row["scripted"])
    return {
        "patch": load_json(DATA_DIR / "bg_summary.json").get("patch", ""),
        "dedup_current_playable": len(rows),
        "registered": registered,
        "scripted": scripted,
        "no_script_required": sum(1 for row in rows if row["no_script_required"]),
        "behavior_covered": sum(1 for row in rows if row["behavior_covered"]),
        "missing_effect": sum(1 for row in rows if row["missing_effect"]),
        "missing_registration": len(rows) - registered,
        "registered_without_script": sum(
            1 for row in rows if row["registered"] and not row["scripted"]
        ),
        "by_category": by_category,
        "notes": [
            "shop_spell is a subset of tavern_spell in the generated data.",
            "no_script_required currently means native keyword-only shop minions.",
            "missing_effect excludes keyword-only minions and is the actionable gameplay-script gap count.",
            "This audit compares local generated current-playable data against HSBRSIM registration/script coverage.",
        ],
    }


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    fieldnames = [
        "card_id",
        "name",
        "category",
        "card_type",
        "tech_level",
        "registered",
        "registered_type",
        "scripted",
        "script_class",
        "no_script_required",
        "behavior_covered",
        "missing_effect",
        "coverage_status",
        "text",
    ]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fieldnames})


def write_markdown(path: Path, summary: dict[str, Any], rows: list[dict[str, Any]]) -> None:
    missing = [row for row in rows if not row["registered"]]
    no_script = [row for row in rows if row["registered"] and not row["scripted"]]
    missing_effect = [row for row in rows if row["missing_effect"]]
    no_script_required = [row for row in rows if row["no_script_required"]]
    lines = [
        "# Current Playable Coverage",
        "",
        f"Patch: `{summary['patch']}`",
        "",
        f"- Deduped current-playable IDs: `{summary['dedup_current_playable']}`",
        f"- Registered in HSBRSIM: `{summary['registered']}`",
        f"- Scripted in HSBRSIM: `{summary['scripted']}`",
        f"- No script required: `{summary['no_script_required']}`",
        f"- Behavior covered: `{summary['behavior_covered']}`",
        f"- Missing effect scripts: `{summary['missing_effect']}`",
        f"- Missing registration: `{summary['missing_registration']}`",
        f"- Registered without script: `{summary['registered_without_script']}`",
        "",
        "## By Category",
        "",
        "| Category | Total | Registered | Scripted | No Script Required | Behavior Covered | Missing Effects | Missing Reg | Registered No Script |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for category, values in summary["by_category"].items():
        lines.append(
            "| "
            + " | ".join(
                [
                    category,
                    str(values["total"]),
                    str(values["registered"]),
                    str(values["scripted"]),
                    str(values["no_script_required"]),
                    str(values["behavior_covered"]),
                    str(values["missing_effect"]),
                    str(values["missing_registration"]),
                    str(values["registered_without_script"]),
                ]
            )
            + " |"
        )
    lines.extend(["", "## Missing Registration", ""])
    for row in missing[:200]:
        lines.append(f"- `{row['card_id']}` {row['name']} ({row['category']})")
    if len(missing) > 200:
        lines.append(f"- ... {len(missing) - 200} more")
    lines.extend(["", "## Missing Effect Scripts", ""])
    for row in missing_effect[:200]:
        lines.append(f"- `{row['card_id']}` {row['name']} ({row['category']})")
    if len(missing_effect) > 200:
        lines.append(f"- ... {len(missing_effect) - 200} more")
    lines.extend(["", "## No Script Required", ""])
    for row in no_script_required[:200]:
        lines.append(f"- `{row['card_id']}` {row['name']} ({row['category']})")
    lines.extend(["", "## Registered Without Script", ""])
    for row in no_script[:200]:
        lines.append(f"- `{row['card_id']}` {row['name']} ({row['category']})")
    if len(no_script) > 200:
        lines.append(f"- ... {len(no_script) - 200} more")
    lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit current playable Battlegrounds card coverage.")
    parser.add_argument("--out-dir", type=Path, default=ROOT / "benchmark_runs" / "playable-coverage")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    args.out_dir.mkdir(parents=True, exist_ok=True)
    playable = load_playable_cards()
    registered = load_registered_cards()
    rows = build_rows(playable, registered)
    summary = summarize(rows)
    output = {"summary": summary, "cards": rows}

    json_path = args.out_dir / "coverage.json"
    csv_path = args.out_dir / "coverage.csv"
    md_path = args.out_dir / "coverage.md"
    json_path.write_text(json.dumps(output, indent=2, sort_keys=True), encoding="utf-8")
    write_csv(csv_path, rows)
    write_markdown(md_path, summary, rows)

    print(f"patch={summary['patch']}")
    print(f"dedup_current_playable={summary['dedup_current_playable']}")
    print(f"registered={summary['registered']}")
    print(f"scripted={summary['scripted']}")
    print(f"no_script_required={summary['no_script_required']}")
    print(f"behavior_covered={summary['behavior_covered']}")
    print(f"missing_effect={summary['missing_effect']}")
    print(f"missing_registration={summary['missing_registration']}")
    print(f"registered_without_script={summary['registered_without_script']}")
    print()
    for category, values in summary["by_category"].items():
        print(
            f"{category}: total={values['total']} registered={values['registered']} "
            f"scripted={values['scripted']} no_script_required={values['no_script_required']} "
            f"covered={values['behavior_covered']} missing_effect={values['missing_effect']} "
            f"missing={values['missing_registration']} "
            f"no_script={values['registered_without_script']}"
        )
    print()
    print(f"wrote {json_path}")
    print(f"wrote {csv_path}")
    print(f"wrote {md_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
