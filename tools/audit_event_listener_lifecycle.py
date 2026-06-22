from __future__ import annotations

import argparse
import ast
import json
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GAME_PATH = ROOT / "hsrl" / "core" / "game.py"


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
    return ""


def call_name(node: ast.AST | None) -> str:
    if isinstance(node, ast.Call):
        return dotted_name(node.func)
    return dotted_name(node)


def function_named(tree: ast.AST, name: str) -> ast.FunctionDef | None:
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == name:
            return node
    return None


def contains_call(node: ast.AST, suffix: str) -> bool:
    return any(
        isinstance(child, ast.Call) and call_name(child).endswith(suffix)
        for child in ast.walk(node)
    )


def scan() -> list[Finding]:
    rel = GAME_PATH.relative_to(ROOT).as_posix()
    try:
        text = GAME_PATH.read_text(encoding="utf-8")
        tree = ast.parse(text, filename=str(GAME_PATH))
    except SyntaxError as exc:
        return [Finding("error", "syntax_error", rel, exc.lineno or 1, str(exc))]

    findings: list[Finding] = []
    broadcast = function_named(tree, "broadcast")
    if broadcast is None:
        findings.append(Finding(
            "error",
            "missing_broadcast",
            rel,
            1,
            "Game.broadcast was not found; listener lifecycle audit cannot verify dispatch.",
        ))
    elif not contains_call(broadcast, "_listener_entity_is_active"):
        findings.append(Finding(
            "error",
            "missing_dispatch_lifecycle_guard",
            rel,
            broadcast.lineno,
            "Game.broadcast must skip inactive minion-owned listeners via _listener_entity_is_active.",
        ))

    guard = function_named(tree, "_listener_entity_is_active")
    if guard is None:
        findings.append(Finding(
            "error",
            "missing_lifecycle_guard",
            rel,
            1,
            "_listener_entity_is_active was not found.",
        ))
        return findings

    guard_text = ast.get_source_segment(text, guard) or ""
    required_fragments = [
        "isinstance(entity, Minion)",
        "entity.dead",
        "Zone.PLAY",
        "Zone.HAND",
    ]
    for fragment in required_fragments:
        if fragment not in guard_text:
            findings.append(Finding(
                "error",
                "incomplete_lifecycle_guard",
                rel,
                guard.lineno,
                f"_listener_entity_is_active is missing required check: {fragment}",
            ))

    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    findings = scan()
    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]

    if args.json:
        print(json.dumps({
            "errors": len(errors),
            "warnings": len(warnings),
            "findings": [asdict(f) for f in findings],
        }, indent=2, sort_keys=True))
    else:
        print(f"event listener lifecycle audit: {len(errors)} errors, {len(warnings)} warnings")
        for finding in findings:
            print(
                f"{finding.severity.upper()} {finding.code} "
                f"{finding.path}:{finding.line} {finding.message}"
            )

    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
