from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hsrl.core.enums import CardType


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
    if isinstance(node, ast.Call):
        return dotted_name(node.func)
    return ""


def is_numeric_constant(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, int)


def is_cardtype_expr(node: ast.AST | None) -> bool:
    if isinstance(node, ast.Attribute) and node.attr == "cardtype":
        return True
    if not isinstance(node, ast.Call):
        return False
    if dotted_name(node.func).endswith("get_tag") and node.args:
        return dotted_name(node.args[0]) == "GameTag.CARDTYPE"
    return False


def is_cardtype_enum_attr(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Attribute) and dotted_name(node.value) == "CardType"


def scan_file(path: Path) -> list[Finding]:
    rel = path.relative_to(ROOT).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return [Finding("error", "syntax_error", rel, exc.lineno or 1, str(exc))]

    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        has_cardtype = any(is_cardtype_expr(operand) for operand in operands)
        if not has_cardtype:
            continue
        if any(is_numeric_constant(operand) for operand in operands):
            findings.append(Finding(
                "error",
                "raw_cardtype_literal",
                rel,
                node.lineno,
                "Card type comparisons must use CardType enum values, not raw DBF/internal numbers.",
            ))
        for operand in operands:
            if is_cardtype_enum_attr(operand) and not hasattr(CardType, operand.attr):
                findings.append(Finding(
                    "error",
                    "unknown_cardtype_enum",
                    rel,
                    node.lineno,
                    f"Unknown CardType.{operand.attr}.",
                ))
    return findings


def iter_python_files() -> list[Path]:
    roots = [
        ROOT / "hsrl" / "cards",
        ROOT / "hsrl" / "core",
    ]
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
        print(f"cardtype literal audit: {len(errors)} errors, {len(warnings)} warnings")
        for finding in findings:
            print(
                f"{finding.severity.upper()} {finding.code} "
                f"{finding.path}:{finding.line} {finding.message}"
            )
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
