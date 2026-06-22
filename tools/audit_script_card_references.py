#!/usr/bin/env python
"""Audit hard-coded card references used by gameplay scripts.

This catches misspelled or stale literal IDs in places that create, transform,
or generate cards. Registered IDs pass, current Blizzard data IDs warn when
they are not pre-registered, and IDs missing from both fail.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


RAW_CARD_TYPES = {
    4: "MINION",
    5: "SPELL",
    10: "HERO_POWER",
    42: "SPELL",
    44: "TRINKET",
}
SPELL_TYPES = {"SPELL", "BLOOD_GEM_CARD"}
INACTIVE_PREFIXES = ("EXAMPLE_", "TOKEN_")
CARD_ID_RE = re.compile(r"^[A-Za-z0-9]+(?:_[A-Za-z0-9]+)+(?:[A-Za-z0-9])?$")
CARD_REF_NAME_RE = re.compile(
    r"(^|_)(ANOMALY|BUDDY|CARD|HERO|MINION|QUEST|REWARD|SPELL|TOKEN|TRINKET)_?IDS?$"
)
KEYWORD_CONTEXTS = {
    "card_id": None,
    "card_ids": None,
    "new_card_id": {"MINION"},
    "replacement_id": {"MINION"},
    "spell_id": SPELL_TYPES,
    "spell_card_id": SPELL_TYPES,
    "token_id": None,
}
CALL_CONTEXTS: dict[str, dict[int, set[str] | None]] = {
    "create_minion": {0: {"MINION"}},
    "create_spell": {0: SPELL_TYPES},
    "create_trinket": {0: {"TRINKET"}},
    "create_anomaly": {0: {"ANOMALY"}},
    "create_quest": {0: {"QUEST"}},
    "create_quest_reward": {0: {"REWARD"}},
    "AddToHand": {0: None},
    "Transform": {1: {"MINION"}},
    "CastGeneratedTavernSpell": {0: SPELL_TYPES},
    "CastRandomGeneratedTavernSpell": {0: SPELL_TYPES},
    "CastSpellOnTarget": {0: SPELL_TYPES},
    "CastSpellOnAll": {0: SPELL_TYPES},
}


@dataclass(frozen=True)
class CardRef:
    path: Path
    line: int
    card_id: str
    context: str
    expected_types: frozenset[str] | None


@dataclass(frozen=True)
class Finding:
    severity: str
    path: Path
    line: int
    card_id: str
    context: str
    message: str


@dataclass(frozen=True)
class RuntimeCheckResult:
    ref: CardRef
    ok: bool
    message: str


def import_card_registries() -> None:
    __import__("hsrl.cards.anomalies", fromlist=["_"])
    __import__("hsrl.cards.heroes", fromlist=["_"])
    __import__("hsrl.cards.minions", fromlist=["_"])
    __import__("hsrl.cards.rewards", fromlist=["_"])
    __import__("hsrl.cards.spells", fromlist=["_"])
    __import__("hsrl.cards.trinkets", fromlist=["_"])


def load_registered_types() -> dict[str, str]:
    import_card_registries()
    from hsrl.core.card_db import CARDS

    return {
        card_id: data.cardtype.name
        for card_id, data in CARDS._cards.items()
    }


def load_current_data_types() -> dict[str, str]:
    path = ROOT / "data" / "bg_cards.json"
    rows = json.loads(path.read_text(encoding="utf-8"))
    current: dict[str, str] = {}
    for row in rows:
        card_id = str(row.get("id") or "")
        if not card_id:
            continue
        raw_type = row.get("card_type")
        current[card_id] = RAW_CARD_TYPES.get(int(raw_type), str(raw_type)) if raw_type is not None else "UNKNOWN"
    return current


def looks_like_card_id(value: str) -> bool:
    if not value or " " in value or "\n" in value:
        return False
    if value.startswith(("BG", "BGS_", "EBG_", "TB_BaconShop_", "TAVERN_", "BANANA_", "EXAMPLE_", "TOKEN_")):
        return True
    return bool(CARD_ID_RE.match(value) and any(ch.isdigit() for ch in value))


def target_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return None


def string_values(node: ast.AST) -> list[tuple[str, int]]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [(node.value, getattr(node, "lineno", 0))]
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        out: list[tuple[str, int]] = []
        for item in node.elts:
            out.extend(string_values(item))
        return out
    if isinstance(node, ast.Dict):
        out = []
        for key, value in zip(node.keys, node.values):
            if key is not None:
                out.extend(string_values(key))
            out.extend(string_values(value))
        return out
    return []


class ScriptCardReferenceVisitor(ast.NodeVisitor):
    def __init__(self, path: Path):
        self.path = path
        self.refs: list[CardRef] = []
        self.module_constants: dict[str, list[str]] = {}
        self.class_constants: dict[str, dict[str, list[str]]] = {}
        self.class_stack: list[str] = []

    def visit_Module(self, node: ast.Module) -> Any:
        self._collect_scope_constants(node.body, self.module_constants, "module")
        self.generic_visit(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> Any:
        class_constants: dict[str, list[str]] = {}
        self._collect_scope_constants(node.body, class_constants, f"class {node.name}")
        self.class_constants[node.name] = class_constants
        self.class_stack.append(node.name)
        self.generic_visit(node)
        self.class_stack.pop()

    def visit_Call(self, node: ast.Call) -> Any:
        name = target_name(node.func)
        if name in CALL_CONTEXTS:
            for index, expected in CALL_CONTEXTS[name].items():
                if index < len(node.args):
                    for card_id, line in self._resolve_card_values(node.args[index]):
                        self._add_ref(card_id, line, f"call {name} arg {index + 1}", expected)
            for keyword in node.keywords:
                if keyword.arg in KEYWORD_CONTEXTS:
                    expected = KEYWORD_CONTEXTS[keyword.arg]
                    for card_id, line in self._resolve_card_values(keyword.value):
                        self._add_ref(card_id, line, f"call {name} keyword {keyword.arg}", expected)
        self.generic_visit(node)

    def _collect_scope_constants(
        self,
        body: list[ast.stmt],
        constants: dict[str, list[str]],
        scope_name: str,
    ) -> None:
        for stmt in body:
            targets: list[ast.expr] = []
            value: ast.AST | None = None
            if isinstance(stmt, ast.Assign):
                targets = list(stmt.targets)
                value = stmt.value
            elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.expr):
                targets = [stmt.target]
                value = stmt.value
            if value is None:
                continue
            for target in targets:
                name = target_name(target)
                if not name or not CARD_REF_NAME_RE.search(name):
                    continue
                values = [card_id for card_id, _line in string_values(value) if looks_like_card_id(card_id)]
                if not values:
                    continue
                constants.setdefault(name, []).extend(values)
                for card_id, line in string_values(value):
                    self._add_ref(card_id, line, f"{scope_name} constant {name}", None)

    def _resolve_card_values(self, node: ast.AST) -> list[tuple[str, int]]:
        direct = [(value, line) for value, line in string_values(node) if looks_like_card_id(value)]
        if direct:
            return direct
        if isinstance(node, ast.Name):
            return [
                (value, getattr(node, "lineno", 0))
                for value in self.module_constants.get(node.id, [])
            ]
        if isinstance(node, ast.Attribute):
            attr = node.attr
            class_names: list[str] = []
            if isinstance(node.value, ast.Name):
                owner = node.value.id
                if owner in {"cls", "self"} and self.class_stack:
                    class_names.append(self.class_stack[-1])
                elif owner in self.class_constants:
                    class_names.append(owner)
            for class_name in reversed(self.class_stack):
                if class_name not in class_names:
                    class_names.append(class_name)
            values: list[tuple[str, int]] = []
            for class_name in class_names:
                for value in self.class_constants.get(class_name, {}).get(attr, []):
                    values.append((value, getattr(node, "lineno", 0)))
            return values
        return []

    def _add_ref(
        self,
        card_id: str,
        line: int,
        context: str,
        expected_types: set[str] | None,
    ) -> None:
        if not looks_like_card_id(card_id):
            return
        self.refs.append(
            CardRef(
                path=self.path,
                line=line,
                card_id=card_id,
                context=context,
                expected_types=frozenset(expected_types) if expected_types else None,
            )
        )


def scan_path(path: Path) -> list[CardRef]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    visitor = ScriptCardReferenceVisitor(path)
    visitor.visit(tree)
    deduped: dict[tuple[Path, int, str, str, frozenset[str] | None], CardRef] = {}
    for ref in visitor.refs:
        deduped[(ref.path, ref.line, ref.card_id, ref.context, ref.expected_types)] = ref
    return list(deduped.values())


def validate_refs(
    refs: list[CardRef],
    registered_types: dict[str, str],
    current_types: dict[str, str],
    strict_data_only: bool,
) -> list[Finding]:
    findings = []
    for ref in refs:
        registered_type = registered_types.get(ref.card_id)
        current_type = current_types.get(ref.card_id)
        known_type = registered_type or current_type
        rel_path = ref.path.relative_to(ROOT)
        if known_type is None:
            severity = "warning" if ref.card_id.startswith(INACTIVE_PREFIXES) else "error"
            findings.append(
                Finding(
                    severity,
                    rel_path,
                    ref.line,
                    ref.card_id,
                    ref.context,
                    "not found in registered cards or current bg_cards.json",
                )
            )
            continue
        if registered_type is None:
            findings.append(
                Finding(
                    "error" if strict_data_only else "warning",
                    rel_path,
                    ref.line,
                    ref.card_id,
                    ref.context,
                    "present in current bg_cards.json but not pre-registered; runtime auto-registration will be used",
                )
            )
        if ref.expected_types and known_type not in ref.expected_types:
            findings.append(
                Finding(
                    "error",
                    rel_path,
                    ref.line,
                    ref.card_id,
                    ref.context,
                    f"expected {'/'.join(sorted(ref.expected_types))}, found {known_type}",
                )
            )
    return findings


def runtime_mode_for_ref(ref: CardRef, current_type: str) -> str:
    context = ref.context
    if "call AddToHand" in context:
        return "hand"
    if "create_minion" in context or ref.expected_types == frozenset({"MINION"}):
        return "minion"
    if "create_spell" in context or (ref.expected_types and ref.expected_types <= SPELL_TYPES):
        return "spell"
    if "create_trinket" in context or ref.expected_types == frozenset({"TRINKET"}):
        return "trinket"
    if "create_anomaly" in context or ref.expected_types == frozenset({"ANOMALY"}):
        return "anomaly"
    if "create_quest_reward" in context or ref.expected_types == frozenset({"REWARD"}):
        return "quest_reward"
    if "create_quest" in context or ref.expected_types == frozenset({"QUEST"}):
        return "quest"
    if current_type == "MINION":
        return "minion"
    if current_type in SPELL_TYPES:
        return "spell"
    if current_type == "TRINKET":
        return "trinket"
    if current_type == "ANOMALY":
        return "anomaly"
    if current_type == "REWARD":
        return "quest_reward"
    if current_type == "QUEST":
        return "quest"
    return "register"


def runtime_validate_data_only_refs(
    refs: list[CardRef],
    registered_types: dict[str, str],
    current_types: dict[str, str],
) -> list[RuntimeCheckResult]:
    from hsrl.core.actions import AddToHand
    from hsrl.core.card_db import CARDS
    from hsrl.core.enums import CardType
    from hsrl.core.game import Game
    from hsrl.core.generated_cards import ensure_bg_card_registered
    from hsrl.core.player import Player

    game = Game([], seed=911)
    game.card_db = CARDS
    game.init_pool()
    player = Player(CARDS.get("EXAMPLE_VANILLA"), game=game)
    game.players.append(player)

    unique: dict[tuple[str, str, frozenset[str] | None], CardRef] = {}
    for ref in refs:
        if ref.card_id in registered_types or ref.card_id not in current_types:
            continue
        unique[(ref.card_id, ref.context, ref.expected_types)] = ref

    results = []
    for ref in unique.values():
        current_type = current_types[ref.card_id]
        mode = runtime_mode_for_ref(ref, current_type)
        before_hand = len(player.hand)
        try:
            entity = None
            if mode == "hand":
                game.queue_action(AddToHand(player, ref.card_id), source=player)
                game.resolve_queue()
                if len(player.hand) <= before_hand:
                    results.append(RuntimeCheckResult(ref, False, "AddToHand did not add an entity"))
                    continue
                entity = player.hand.pop()
            elif mode == "minion":
                entity = game.create_minion(ref.card_id)
            elif mode == "spell":
                entity = game.create_spell(ref.card_id)
            elif mode == "trinket":
                ensure_bg_card_registered(game, ref.card_id)
                entity = game.card_db.create_trinket(ref.card_id, game=game)
            elif mode == "anomaly":
                ensure_bg_card_registered(game, ref.card_id)
                entity = game.card_db.create_anomaly(ref.card_id, game=game)
            elif mode == "quest":
                ensure_bg_card_registered(game, ref.card_id)
                entity = game.card_db.create_quest(ref.card_id, game=game)
            elif mode == "quest_reward":
                ensure_bg_card_registered(game, ref.card_id)
                entity = game.card_db.create_quest_reward(ref.card_id, game=game)
            else:
                ensure_bg_card_registered(game, ref.card_id)
                entity = game.card_db.get(ref.card_id)
        except Exception as exc:  # noqa: BLE001
            results.append(RuntimeCheckResult(ref, False, f"{mode} creation raised {type(exc).__name__}: {exc}"))
            continue

        if entity is None:
            results.append(RuntimeCheckResult(ref, False, f"{mode} creation returned None"))
            continue

        data = getattr(entity, "data", entity)
        cardtype = getattr(data, "cardtype", None)
        if mode == "hand" and current_type in SPELL_TYPES and cardtype != CardType.SPELL:
            results.append(RuntimeCheckResult(ref, False, f"AddToHand created {cardtype} for spell data"))
            continue
        if mode == "hand" and current_type == "MINION" and cardtype != CardType.MINION:
            results.append(RuntimeCheckResult(ref, False, f"AddToHand created {cardtype} for minion data"))
            continue
        expected = ref.expected_types
        if expected and cardtype is not None and cardtype.name not in expected:
            results.append(RuntimeCheckResult(ref, False, f"{mode} created {cardtype.name}, expected {'/'.join(sorted(expected))}"))
            continue
        results.append(RuntimeCheckResult(ref, True, f"{mode} creation ok"))
    return results


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Audit hard-coded card IDs in gameplay scripts.")
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        default=[ROOT / "hsrl" / "cards", ROOT / "hsrl" / "core"],
        help="Files or directories to scan.",
    )
    parser.add_argument(
        "--strict-data-only",
        action="store_true",
        help="Treat IDs present only in bg_cards.json as errors instead of warnings.",
    )
    parser.add_argument(
        "--no-runtime-data-only",
        action="store_true",
        help="Skip runtime creation checks for data-only references.",
    )
    return parser.parse_args(argv)


def iter_python_files(paths: list[Path]) -> list[Path]:
    files: list[Path] = []
    for path in paths:
        resolved = path if path.is_absolute() else ROOT / path
        if resolved.is_dir():
            files.extend(sorted(resolved.rglob("*.py")))
        elif resolved.suffix == ".py":
            files.append(resolved)
    return sorted(set(files))


def main(argv: list[str] | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    registered_types = load_registered_types()
    current_types = load_current_data_types()

    refs: list[CardRef] = []
    for path in iter_python_files(args.paths):
        refs.extend(scan_path(path))

    findings = validate_refs(refs, registered_types, current_types, args.strict_data_only)
    runtime_results = [] if args.no_runtime_data_only else runtime_validate_data_only_refs(
        refs,
        registered_types,
        current_types,
    )
    runtime_errors = [result for result in runtime_results if not result.ok]
    errors = [finding for finding in findings if finding.severity == "error"]
    warnings = [finding for finding in findings if finding.severity == "warning"]
    for result in runtime_errors:
        rel_path = result.ref.path.relative_to(ROOT)
        errors.append(
            Finding(
                "error",
                rel_path,
                result.ref.line,
                result.ref.card_id,
                result.ref.context,
                result.message,
            )
        )

    for title, rows in (("ERROR", errors), ("WARN", warnings)):
        for finding in rows:
            print(
                f"[{title}] {finding.path}:{finding.line} {finding.card_id} "
                f"({finding.context}) - {finding.message}"
            )

    print(
        f"[SUMMARY] scanned_refs={len(refs)} errors={len(errors)} warnings={len(warnings)} "
        f"registered={len(registered_types)} current_data={len(current_types)} "
        f"runtime_checked={len(runtime_results)}"
    )
    if errors:
        return 1
    print("[PASS] Hard-coded card references resolve to registered or current data IDs.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
