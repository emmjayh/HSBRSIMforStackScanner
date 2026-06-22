from __future__ import annotations

import argparse
import ast
import json
import sys
from dataclasses import asdict, dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

HIGH_RISK_EVENTS = {
    "ADD_TO_HAND",
    "AVENGE_TRIGGER",
    "BATTLECRY_TRIGGER",
    "CARD_BOUGHT",
    "DEATH",
    "DISCOVER",
    "GOLD_SPENT",
    "HERO_POWER_USED",
    "MAGNETIZED",
    "MINION_BOUGHT",
    "MINION_OVERFLOW",
    "MINION_PLAYED",
    "MINION_SOLD",
    "SPELL_CAST_ON_MINION",
    "SUMMON",
    "TAVERN_REFRESH",
    "TAVERN_UPGRADED",
    "TAVERN_SPELL_CAST",
}

LIFECYCLE_EVENTS = {
    "COMBAT_END",
    "END_OF_COMBAT",
    "PLAYER_DEFEATED",
    "PRE_COMBAT_CLEANUP",
    "RECRUIT_BEGIN",
    "RECRUIT_END",
    "START_OF_COMBAT",
    "TURN_BEGIN",
    "TURN_END",
}

GLOBAL_ANOMALY_PATHS = {
    "hsrl/cards/anomalies/scripts.py",
}


@dataclass
class Finding:
    severity: str
    code: str
    path: str
    line: int
    event: str
    message: str


@dataclass
class ListenerRecord:
    path: str
    line: int
    event: str
    has_condition: bool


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


def has_condition(call: ast.Call) -> bool:
    return any(kw.arg == "condition" and not isinstance(kw.value, ast.Constant) for kw in call.keywords)


def iter_python_files() -> list[Path]:
    roots = [
        ROOT / "hsrl" / "cards" / "anomalies",
        ROOT / "hsrl" / "cards" / "heroes",
        ROOT / "hsrl" / "cards" / "minions",
        ROOT / "hsrl" / "cards" / "rewards",
        ROOT / "hsrl" / "cards" / "spells",
        ROOT / "hsrl" / "cards" / "trinkets",
    ]
    return sorted(path for root in roots for path in root.rglob("*.py"))


def scan_file(path: Path) -> tuple[list[ListenerRecord], list[Finding]]:
    rel = path.relative_to(ROOT).as_posix()
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        finding = Finding(
            severity="error",
            code="syntax_error",
            path=rel,
            line=exc.lineno or 1,
            event="",
            message=str(exc),
        )
        return [], [finding]

    records: list[ListenerRecord] = []
    findings: list[Finding] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not call_name(node).endswith("EventListener"):
            continue

        event = event_listener_event_name(node)
        if event is None:
            findings.append(Finding(
                severity="warning",
                code="dynamic_event_name",
                path=rel,
                line=node.lineno,
                event="",
                message="EventListener event name is dynamic; scope audit cannot classify it.",
            ))
            continue

        record = ListenerRecord(
            path=rel,
            line=node.lineno,
            event=event,
            has_condition=has_condition(node),
        )
        records.append(record)

        if record.has_condition:
            continue
        if event in HIGH_RISK_EVENTS:
            if rel in GLOBAL_ANOMALY_PATHS:
                findings.append(Finding(
                    severity="warning",
                    code="global_anomaly_listener",
                    path=rel,
                    line=node.lineno,
                    event=event,
                    message="High-risk anomaly listener is intentionally global; review when anomaly scope changes.",
                ))
            else:
                findings.append(Finding(
                    severity="error",
                    code="unscoped_high_risk_listener",
                    path=rel,
                    line=node.lineno,
                    event=event,
                    message="High-risk event listener has no condition; player-owned card effects must filter owner events.",
                ))
        elif event not in LIFECYCLE_EVENTS:
            findings.append(Finding(
                severity="warning",
                code="unclassified_unscoped_listener",
                path=rel,
                line=node.lineno,
                event=event,
                message="Unscoped listener uses an event outside the known high-risk/lifecycle sets; classify it.",
            ))

    return records, findings


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--strict", action="store_true", help="Fail on warnings as well as errors.")
    args = parser.parse_args()

    records: list[ListenerRecord] = []
    findings: list[Finding] = []
    for path in iter_python_files():
        file_records, file_findings = scan_file(path)
        records.extend(file_records)
        findings.extend(file_findings)

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]
    missing_condition = [r for r in records if not r.has_condition]

    output = {
        "total_listeners": len(records),
        "missing_condition": len(missing_condition),
        "errors": len(errors),
        "warnings": len(warnings),
        "findings": [asdict(f) for f in findings],
    }

    if args.json:
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        print(
            "event listener scope audit: "
            f"{len(errors)} errors, {len(warnings)} warnings, "
            f"{len(missing_condition)}/{len(records)} listeners without conditions"
        )
        for finding in findings:
            print(
                f"{finding.severity.upper()} {finding.code} "
                f"{finding.path}:{finding.line} {finding.event} {finding.message}"
            )

    return 1 if errors or (args.strict and warnings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
