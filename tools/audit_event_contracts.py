from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


@dataclass
class Finding:
    severity: str
    code: str
    path: str
    line: int
    message: str


def dotted_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted_name(node.value)
        return f"{base}.{node.attr}" if base else node.attr
    if isinstance(node, ast.Constant):
        return str(node.value)
    return ""


def call_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Call):
        return dotted_name(node.func)
    return dotted_name(node)


def is_cast_tavern_spell_call(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Call) and call_name(node).endswith("CastTavernSpell")


def literal_event_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return node.id
    return dotted_name(node)


def event_listener_event_name(call: ast.Call) -> str | None:
    for kw in call.keywords:
        if kw.arg == "event_name":
            return literal_event_name(kw.value)
    if call.args:
        return literal_event_name(call.args[0])
    return None


def event_listener_condition(call: ast.Call) -> ast.Lambda | None:
    for kw in call.keywords:
        if kw.arg == "condition" and isinstance(kw.value, ast.Lambda):
            return kw.value
    return None


def has_keyword(call: ast.Call, name: str) -> bool:
    return any(kw.arg == name for kw in call.keywords)


def first_cast_arg_is_literal(call: ast.Call) -> bool:
    if len(call.args) >= 2 and isinstance(call.args[1], ast.Constant):
        return True
    return any(
        kw.arg == "spell_card_id" and isinstance(kw.value, ast.Constant)
        for kw in call.keywords
    )


def scan_file(path: Path) -> list[Finding]:
    rel = path.relative_to(ROOT).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return [Finding("error", "syntax_error", rel, exc.lineno or 1, str(exc))]

    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue

        name = call_name(node)

        if name.endswith("EventListener") and event_listener_event_name(node) == "TAVERN_SPELL_CAST":
            condition = event_listener_condition(node)
            if condition is not None and len(condition.args.args) >= 2:
                first = condition.args.args[0].arg.lower()
                second = condition.args.args[1].arg.lower()
                first_playerish = first in {"player", "p", "controller", "owner"}
                second_spellish = "spell" in second or second in {"s", "card"}
                if first_playerish and second_spellish:
                    findings.append(Finding(
                        "error",
                        "tavern_spell_listener_arg_order",
                        rel,
                        node.lineno,
                        "TAVERN_SPELL_CAST listeners receive (spell, player); this lambda looks reversed.",
                    ))

        if name.endswith("queue_action") and node.args and is_cast_tavern_spell_call(node.args[0]):
            if not has_keyword(node, "source"):
                findings.append(Finding(
                    "error",
                    "queued_cast_without_source",
                    rel,
                    node.lineno,
                    "queue_action(CastTavernSpell(...)) must pass source=the spell entity, not default to player 1.",
                ))

        if is_cast_tavern_spell_call(node) and first_cast_arg_is_literal(node):
            if rel != "hsrl/core/actions.py":
                findings.append(Finding(
                    "warning",
                    "event_only_generated_spell",
                    rel,
                    node.lineno,
                    "Hard-coded CastTavernSpell records an event but does not execute the spell effect; prefer CastGeneratedTavernSpell when modeling a cast spell.",
                ))

    return findings


def iter_python_files() -> list[Path]:
    roots = [ROOT / "hsrl" / "cards", ROOT / "hsrl" / "core"]
    return sorted(path for root in roots for path in root.rglob("*.py"))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    findings: list[Finding] = []
    for path in iter_python_files():
        findings.extend(scan_file(path))

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]

    if args.json:
        print(json.dumps({
            "errors": len(errors),
            "warnings": len(warnings),
            "findings": [asdict(f) for f in findings],
        }, indent=2, sort_keys=True))
    else:
        print(f"event contract audit: {len(errors)} errors, {len(warnings)} warnings")
        for finding in findings:
            print(
                f"{finding.severity.upper()} {finding.code} "
                f"{finding.path}:{finding.line} {finding.message}"
            )

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
