from __future__ import annotations

import argparse
import ast
import json
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

# Engine compatibility: a few event names have legacy/manual broadcast paths in
# tests and tools that send an extra contextual argument. Listener predicates
# should tolerate these shapes when the event is public.
COMPATIBLE_EVENT_ARITIES: dict[str, set[int]] = {
    "DEATH": {1, 2},
}


@dataclass
class Finding:
    severity: str
    code: str
    path: str
    line: int
    event: str
    message: str


@dataclass(frozen=True)
class Arity:
    required: int
    maximum: int | None

    def accepts(self, count: int) -> bool:
        if count < self.required:
            return False
        if self.maximum is None:
            return True
        return count <= self.maximum

    def describe(self) -> str:
        if self.maximum is None:
            return f"{self.required}+"
        if self.required == self.maximum:
            return str(self.required)
        return f"{self.required}-{self.maximum}"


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


def literal_event_name(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return node.id
    name = dotted_name(node)
    return name or None


def event_listener_event_name(call: ast.Call) -> str | None:
    for kw in call.keywords:
        if kw.arg == "event_name":
            return literal_event_name(kw.value)
    if call.args:
        return literal_event_name(call.args[0])
    return None


def event_listener_condition(call: ast.Call) -> ast.AST | None:
    for kw in call.keywords:
        if kw.arg == "condition":
            return kw.value
    return None


def function_arity(args: ast.arguments) -> Arity:
    positional = list(args.posonlyargs) + list(args.args)
    required = len(positional) - len(args.defaults)
    maximum = None if args.vararg is not None else len(positional)
    return Arity(required=required, maximum=maximum)


def condition_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    return None


def iter_python_files() -> list[Path]:
    roots = [ROOT / "hsrl" / "cards", ROOT / "hsrl" / "core"]
    return sorted(path for root in roots for path in root.rglob("*.py"))


def scan_broadcast_arities(paths: list[Path]) -> tuple[dict[str, set[int]], list[Finding]]:
    arities: dict[str, set[int]] = {}
    findings: list[Finding] = []
    for path in paths:
        rel = path.relative_to(ROOT).as_posix()
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError as exc:
            findings.append(Finding(
                "error",
                "syntax_error",
                rel,
                exc.lineno or 1,
                "",
                str(exc),
            ))
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not call_name(node.func).endswith("broadcast"):
                continue
            if not node.args:
                findings.append(Finding(
                    "warning",
                    "dynamic_broadcast_event",
                    rel,
                    node.lineno,
                    "",
                    "broadcast call has no positional event name; arity audit cannot classify it.",
                ))
                continue
            event = literal_event_name(node.args[0])
            if event is None:
                findings.append(Finding(
                    "warning",
                    "dynamic_broadcast_event",
                    rel,
                    node.lineno,
                    "",
                    "broadcast event name is dynamic; arity audit cannot classify it.",
                ))
                continue
            arities.setdefault(event, set()).add(max(0, len(node.args) - 1))
    for event, counts in COMPATIBLE_EVENT_ARITIES.items():
        arities.setdefault(event, set()).update(counts)
    return arities, findings


def scan_listener_arities(
    path: Path,
    event_arities: dict[str, set[int]],
) -> list[Finding]:
    rel = path.relative_to(ROOT).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return [Finding("error", "syntax_error", rel, exc.lineno or 1, "", str(exc))]

    function_defs: dict[str, ast.arguments] = {
        node.name: node.args
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }

    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not call_name(node).endswith("EventListener"):
            continue
        event = event_listener_event_name(node)
        if event is None:
            findings.append(Finding(
                "warning",
                "dynamic_listener_event",
                rel,
                node.lineno,
                "",
                "EventListener event name is dynamic; arity audit cannot classify it.",
            ))
            continue

        condition = event_listener_condition(node)
        if condition is None or isinstance(condition, ast.Constant):
            continue
        if isinstance(condition, ast.Lambda):
            arity = function_arity(condition.args)
            condition_label = "lambda"
        else:
            name = condition_name(condition)
            if name is None or name not in function_defs:
                findings.append(Finding(
                    "warning",
                    "dynamic_listener_condition",
                    rel,
                    node.lineno,
                    event,
                    "Listener condition is dynamic; arity audit cannot inspect it.",
                ))
                continue
            arity = function_arity(function_defs[name])
            condition_label = name

        counts = event_arities.get(event)
        if not counts:
            findings.append(Finding(
                "warning",
                "unknown_event_arity",
                rel,
                node.lineno,
                event,
                "No broadcast arity was found for this event; add a contract override if this event is valid.",
            ))
            continue

        rejected = sorted(count for count in counts if not arity.accepts(count))
        if rejected:
            findings.append(Finding(
                "error",
                "listener_condition_arity_mismatch",
                rel,
                node.lineno,
                event,
                (
                    f"{condition_label} accepts {arity.describe()} argument(s), "
                    f"but {event} is broadcast with {sorted(counts)} argument(s); "
                    f"rejected {rejected}."
                ),
            ))

    return findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="Fail on warnings as well as errors.")
    args = parser.parse_args()

    paths = iter_python_files()
    event_arities, findings = scan_broadcast_arities(paths)
    for path in paths:
        findings.extend(scan_listener_arities(path, event_arities))

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]

    if args.json:
        print(json.dumps({
            "events": {event: sorted(counts) for event, counts in sorted(event_arities.items())},
            "errors": len(errors),
            "warnings": len(warnings),
            "findings": [asdict(f) for f in findings],
        }, indent=2, sort_keys=True))
    else:
        print(f"event listener arity audit: {len(errors)} errors, {len(warnings)} warnings")
        for finding in findings:
            print(
                f"{finding.severity.upper()} {finding.code} "
                f"{finding.path}:{finding.line} {finding.event} {finding.message}"
            )

    return 1 if errors or (args.strict and warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
