from __future__ import annotations

import argparse
import inspect
import json
import re
import sys
import types
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@dataclass
class Finding:
    severity: str
    code: str
    card_id: str
    name: str
    category: str
    script_class: str
    message: str


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def normalize_text(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = text.replace("[x]", " ")
    text = text.replace("@", " ")
    text = re.sub(r"\{[^}]*\}", " ", text)
    text = re.sub(r"[^a-zA-Z0-9' ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _source(obj: Any) -> str:
    try:
        return inspect.getsource(obj)
    except (OSError, TypeError):
        return ""


def source_for_script(script: Any | None, registered: dict[str, Any] | None = None) -> str:
    if script is None:
        return ""
    parts: list[str] = []
    seen: set[int] = set()

    def append_obj(obj: Any) -> None:
        if obj is None:
            return
        obj_id = id(obj)
        if obj_id in seen:
            return
        seen.add(obj_id)
        text = _source(obj)
        if text:
            parts.append(text)

    append_obj(script)
    for base in getattr(script, "__mro__", ())[1:]:
        if base is object:
            continue
        append_obj(base)

    module = inspect.getmodule(script)
    if isinstance(module, types.ModuleType) and parts:
        module_dict = vars(module)
        class_source = "\n".join(parts)
        for name in sorted(set(re.findall(r"\b_?[A-Za-z]\w*\b", class_source))):
            if name.startswith("__"):
                continue
            obj = module_dict.get(name)
            if inspect.isclass(obj) or inspect.isfunction(obj):
                if getattr(obj, "__module__", None) == module.__name__:
                    append_obj(obj)

    if registered is not None and parts:
        referenced_ids = set(re.findall(r"['\"]([A-Z0-9][A-Z0-9_]+(?:t|_GOLDEN)?)['\"]", "\n".join(parts)))
        for card_id in sorted(referenced_ids):
            ref_card = registered.get(card_id)
            ref_script = getattr(ref_card, "scripts", None) if ref_card is not None else None
            if ref_script is not None and ref_script is not script:
                append_obj(ref_script)

    return "\n".join(parts)


def load_playable_cards() -> dict[str, dict[str, Any]]:
    from tools.audit_playable_coverage import load_playable_cards as _load_playable_cards

    return _load_playable_cards()


def load_registered_cards() -> dict[str, Any]:
    from tools.run_benchmark import import_card_registries
    from hsrl.core.card_db import CARDS

    import_card_registries()
    return CARDS._cards


def build_spell_name_index(playable: dict[str, dict[str, Any]]) -> dict[str, str]:
    index: dict[str, str] = {}
    for card_id, row in playable.items():
        if "tavern_spell" not in row["categories"] and "shop_spell" not in row["categories"]:
            continue
        name = normalize_text(str(row.get("name", "")))
        if len(name) < 4:
            continue
        index.setdefault(name, card_id)
    return dict(sorted(index.items(), key=lambda item: len(item[0]), reverse=True))


COUNT_WORDS = ("two", "three", "four", "five", "2", "3", "4", "5")


def named_casts(text: str, spell_name_to_id: dict[str, str]) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    padded = f" {text} "
    for spell_name, spell_id in spell_name_to_id.items():
        phrases = [f" cast {spell_name} "]
        phrases.extend(f" cast {word} {spell_name} " for word in COUNT_WORDS)
        if any(phrase in padded for phrase in phrases):
            hits.append((spell_name, spell_id))
    return hits


def script_name(card: Any | None) -> str:
    script = getattr(card, "scripts", None) if card is not None else None
    return getattr(script, "__name__", "") if script is not None else ""


def category(row: dict[str, Any]) -> str:
    return ",".join(row.get("categories") or [])


def add_finding(
    findings: list[Finding],
    severity: str,
    code: str,
    row: dict[str, Any],
    card: Any | None,
    message: str,
) -> None:
    findings.append(Finding(
        severity=severity,
        code=code,
        card_id=row["card_id"],
        name=str(row.get("name", row["card_id"])),
        category=category(row),
        script_class=script_name(card),
        message=message,
    ))


def audit_card(
    row: dict[str, Any],
    card: Any | None,
    spell_name_to_id: dict[str, str],
    registered: dict[str, Any],
    findings: list[Finding],
) -> None:
    text = normalize_text(str(row.get("text", "")))
    script = getattr(card, "scripts", None) if card is not None else None
    source = source_for_script(script, registered)
    source_lower = source.lower()

    for spell_name, spell_id in named_casts(text, spell_name_to_id):
        if row["card_id"] == spell_id:
            continue
        if script is None:
            add_finding(
                findings,
                "error",
                "named_cast_missing_script",
                row,
                card,
                f"Card text casts {spell_name!r} ({spell_id}) but no script is registered.",
            )
            continue
        if spell_id not in source:
            add_finding(
                findings,
                "error",
                "named_cast_missing_spell_id",
                row,
                card,
                f"Card text casts {spell_name!r} ({spell_id}) but the script source does not reference that card id.",
            )
        if "CastGeneratedTavernSpell" not in source:
            add_finding(
                findings,
                "error",
                "named_cast_event_only",
                row,
                card,
                f"Card text casts {spell_name!r}; generated casts should use CastGeneratedTavernSpell so the spell effect runs.",
            )

    if re.search(r"\bcast (?:a |[0-9]+ |five |four |three |two )?random tavern spells?\b", text):
        if "CastRandomGeneratedTavernSpell" not in source:
            add_finding(
                findings,
                "warning",
                "random_tavern_spell_cast_needs_generated_path",
                row,
                card,
                "Card text casts random Tavern spell(s); verify this chooses real spell IDs and executes their effects, not only TAVERN_SPELL_CAST.",
            )

    has_tavern_spell_cast_trigger = any(
        phrase in text
        for phrase in (
            "whenever you cast a tavern spell",
            "after you cast a tavern spell",
            "once per turn after you cast a tavern spell",
            "your first tavern spell",
        )
    )
    if has_tavern_spell_cast_trigger:
        if (
            "tavern_spell_cast" not in source_lower
            and "on_spell_cast" not in source_lower
        ):
            add_finding(
                findings,
                "error",
                "missing_tavern_spell_cast_listener",
                row,
                card,
                "Card text reacts to casting Tavern spells, but script source has no TAVERN_SPELL_CAST or on_spell_cast hook.",
            )

    if "tavern spell you've cast this game" in text or "tavern spells you've cast this game" in text:
        if "TAVERN_SPELLS_CAST_THIS_GAME" not in source:
            add_finding(
                findings,
                "error",
                "missing_tavern_spell_count",
                row,
                card,
                "Card text scales from Tavern spells cast this game, but script source does not read TAVERN_SPELLS_CAST_THIS_GAME.",
            )

    if "your tavern spells give" in text:
        if "TAVERN_SPELL_" not in source and "ImproveTavernSpellBuff" not in source:
            add_finding(
                findings,
                "error",
                "missing_tavern_spell_bonus_hook",
                row,
                card,
                "Card text modifies Tavern spell stat grants, but script source has no Tavern spell bonus hook.",
            )

    if "whenever you cast a spellcraft spell" in text:
        if "SPELLCRAFT_CAST" not in source:
            add_finding(
                findings,
                "error",
                "missing_spellcraft_cast_listener",
                row,
                card,
                "Card text reacts to Spellcraft casts, but script source has no SPELLCRAFT_CAST listener.",
            )

    if "give four random friendly minions" in text:
        if "BuffTavernScript" in source or "BuffTavern(" in source:
            add_finding(
                findings,
                "error",
                "four_random_friendlies_targets_tavern",
                row,
                card,
                "Card text targets four random friendly minions, but script appears to buff the Tavern.",
            )
        if "sample" not in source_lower or "Buff(" not in source:
            add_finding(
                findings,
                "error",
                "four_random_friendlies_missing_sample",
                row,
                card,
                "Card text targets four random friendly minions, but script source does not sample board minions and Buff them.",
            )

    if re.search(r"\bafter you spend [0-9 ]*gold\b", text):
        if (
            "GOLD_SPENT" not in source
            and "on_spend_gold" not in source
            and "CounterSpendGold" not in source
        ):
            add_finding(
                findings,
                "warning",
                "spend_gold_trigger_needs_hook_review",
                row,
                card,
                "Card text reacts to spending Gold; verify the script uses a spend-gold hook and counts amount correctly.",
            )


def write_markdown(path: Path, findings: list[Finding]) -> None:
    by_severity = {"error": [], "warning": []}
    for finding in findings:
        by_severity.setdefault(finding.severity, []).append(finding)
    lines = [
        "# Mechanic Contract Audit",
        "",
        f"- Errors: `{len(by_severity.get('error', []))}`",
        f"- Warnings: `{len(by_severity.get('warning', []))}`",
        "",
    ]
    for severity in ("error", "warning"):
        group = by_severity.get(severity, [])
        lines.extend([f"## {severity.title()}s", ""])
        if not group:
            lines.append("- None")
            lines.append("")
            continue
        for finding in group:
            lines.append(
                f"- `{finding.card_id}` {finding.name} ({finding.category}) "
                f"`{finding.script_class}`: `{finding.code}` - {finding.message}"
            )
        lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit card text against high-risk script mechanics.")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="Fail on warnings too.")
    parser.add_argument("--out-dir", type=Path, default=None)
    args = parser.parse_args()

    playable = load_playable_cards()
    registered = load_registered_cards()
    spell_name_to_id = build_spell_name_index(playable)

    findings: list[Finding] = []
    for card_id, row in sorted(playable.items()):
        audit_card(row, registered.get(card_id), spell_name_to_id, registered, findings)

    errors = [finding for finding in findings if finding.severity == "error"]
    warnings = [finding for finding in findings if finding.severity == "warning"]

    payload = {
        "errors": len(errors),
        "warnings": len(warnings),
        "findings": [asdict(finding) for finding in findings],
    }

    if args.out_dir is not None:
        args.out_dir.mkdir(parents=True, exist_ok=True)
        (args.out_dir / "mechanic_contracts.json").write_text(
            json.dumps(payload, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        write_markdown(args.out_dir / "mechanic_contracts.md", findings)

    if args.json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(f"mechanic contract audit: {len(errors)} errors, {len(warnings)} warnings")
        for finding in findings:
            print(
                f"{finding.severity.upper()} {finding.code} "
                f"{finding.card_id} {finding.name} [{finding.script_class}] "
                f"{finding.message}"
            )

    return 1 if errors or (args.strict and warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
