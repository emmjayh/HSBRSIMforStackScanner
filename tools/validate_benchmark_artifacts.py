from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from benchmark_status import apply_manifest_defaults, build_status_export, read_manifest


APP_FILENAMES = {
    "summary": "benchmark-summary.json",
    "plan": "benchmark-plan.json",
    "status": "benchmark-status.json",
}
INACTIVE_BENCHMARK_PREFIXES = ("EXAMPLE_", "TOKEN_", "BGDUO_")


class Reporter:
    def __init__(self) -> None:
        self.failures: list[str] = []
        self.warnings: list[str] = []
        self.lines: list[str] = []

    def ok(self, message: str) -> None:
        self.lines.append(f"[OK] {message}")

    def warn(self, message: str) -> None:
        self.warnings.append(message)
        self.lines.append(f"[WARN] {message}")

    def fail(self, message: str) -> None:
        self.failures.append(message)
        self.lines.append(f"[FAIL] {message}")

    def print(self) -> None:
        for line in self.lines:
            print(line)
        print(
            f"Validation complete: {len(self.failures)} failure(s), "
            f"{len(self.warnings)} warning(s)."
        )


def read_json_object(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def plan_root(plan: Path) -> Path:
    return plan.parent if plan.is_file() else plan


def default_summary_path(plan: Path) -> Path:
    return plan_root(plan) / "merged" / "summary.json"


def default_html_path(plan: Path) -> Path:
    return plan_root(plan) / "merged" / "index.html"


def default_status_path(plan: Path) -> Path:
    return plan_root(plan) / "status.json"


def compact(value: int | float) -> str:
    number = float(value or 0)
    if abs(number) >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if abs(number) >= 1_000:
        return f"{number / 1_000:.1f}k"
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}"


def inactive_ids(values: list[Any]) -> list[str]:
    return sorted(
        {
            str(value)
            for value in values
            if str(value).startswith(INACTIVE_BENCHMARK_PREFIXES)
        }
    )


def validate_plan_shape(manifest: dict[str, Any], args: argparse.Namespace, reporter: Reporter) -> None:
    config = manifest.get("config", {})
    shards = manifest.get("shards", [])
    if not isinstance(config, dict):
        reporter.fail("manifest missing config object")
        return
    if not isinstance(shards, list) or not shards:
        reporter.fail("manifest missing non-empty shards array")
        return

    planned_games = int(config.get("games") or manifest.get("totals", {}).get("planned_games") or 0)
    expected_games = args.expected_games or planned_games
    shard_games = sum(int(row.get("games", 0) or 0) for row in shards)
    shard_ids = [str(row.get("id", "")) for row in shards]
    seed_ranges = [
        (int(row.get("seed_start", 0) or 0), int(row.get("seed_end_exclusive", 0) or 0))
        for row in shards
    ]

    if planned_games != expected_games:
        reporter.fail(f"manifest plans {planned_games} games; expected {expected_games}")
    else:
        reporter.ok(f"manifest plans {compact(planned_games)} games")
    if shard_games != planned_games:
        reporter.fail(f"shard games sum to {shard_games}; manifest plans {planned_games}")
    else:
        reporter.ok(f"{len(shards)} shard(s) cover {compact(shard_games)} games")
    if len(set(shard_ids)) != len(shard_ids):
        reporter.fail("manifest shard IDs are not unique")
    else:
        reporter.ok("manifest shard IDs are unique")

    sorted_ranges = sorted(seed_ranges)
    for index, (start, end) in enumerate(sorted_ranges):
        if end <= start:
            reporter.fail(f"invalid seed range {start}..{end}")
        if index > 0 and start < sorted_ranges[index - 1][1]:
            reporter.fail(f"overlapping seed range starts at {start}")
            break
    else:
        reporter.ok("manifest seed ranges are non-overlapping")

    paths = manifest.get("paths", {})
    required_paths = [
        "run_script",
        "run_machine_script",
        "merge_script",
        "status_json",
        "status_csv",
        "watch_status_script",
    ]
    missing_paths = [name for name in required_paths if not paths.get(name)]
    if missing_paths:
        reporter.warn(f"manifest missing generated path entries: {', '.join(missing_paths)}")
    else:
        reporter.ok("manifest includes generated run/status/merge paths")

    real_only = bool(config.get("real_only"))
    if args.real_only and not real_only:
        reporter.fail("manifest config.real_only is not true")
    if real_only or args.real_only:
        fake_hero_ids = inactive_ids(list(config.get("hero_ids", []) or []))
        command_tokens = [
            str(token)
            for shard in shards
            for token in list(shard.get("command", []) or [])
        ]
        fake_command_ids = inactive_ids(command_tokens)
        missing_real_flag = [str(shard.get("id", "")) for shard in shards if "--real-only" not in list(shard.get("command", []) or [])]
        if fake_hero_ids:
            reporter.fail(f"real-only manifest includes inactive/test hero IDs: {', '.join(fake_hero_ids)}")
        elif fake_command_ids:
            reporter.fail(f"real-only shard commands include inactive/test IDs: {', '.join(fake_command_ids)}")
        elif missing_real_flag:
            reporter.fail(f"real-only shard command(s) missing --real-only: {', '.join(missing_real_flag[:5])}")
        else:
            reporter.ok("real-only manifest excludes inactive/test hero IDs")


def live_status(manifest: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    status_args = argparse.Namespace(
        plan=args.plan,
        machines=None,
        target_hours=None,
        machine_rate=None,
    )
    apply_manifest_defaults(status_args, manifest)
    return build_status_export(manifest, status_args)


def validate_status_export(status: dict[str, Any], allow_incomplete: bool, reporter: Reporter) -> None:
    summary = status.get("summary", {})
    if not isinstance(summary, dict):
        reporter.fail("status export missing summary object")
        return
    planned = int(summary.get("planned_games", 0) or 0)
    succeeded = int(summary.get("succeeded_games", 0) or 0)
    complete = int(summary.get("complete_shards", 0) or 0)
    planned_shards = int(summary.get("planned_shards", 0) or 0)
    review = int(summary.get("review_shards", 0) or 0)
    pending = int(summary.get("pending_shards", 0) or 0)
    merge_ready = bool(summary.get("merge_ready"))

    if merge_ready:
        reporter.ok(f"live status is merge-ready: {complete}/{planned_shards} shard(s)")
    elif allow_incomplete:
        reporter.warn(
            f"live status is incomplete: {complete}/{planned_shards} shard(s), "
            f"{compact(succeeded)}/{compact(planned)} games, {review} review, {pending} pending"
        )
    else:
        reporter.fail(
            f"live status is not merge-ready: {complete}/{planned_shards} shard(s), "
            f"{compact(succeeded)}/{compact(planned)} games, {review} review, {pending} pending"
        )


def validate_summary(
    summary_path: Path,
    manifest: dict[str, Any],
    args: argparse.Namespace,
    reporter: Reporter,
) -> dict[str, Any] | None:
    if not summary_path.exists():
        message = f"merged summary missing: {summary_path}"
        if args.allow_incomplete:
            reporter.warn(message)
            return None
        reporter.fail(message)
        return None

    try:
        summary = read_json_object(summary_path)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        reporter.fail(f"merged summary unreadable: {exc}")
        return None

    totals = summary.get("totals", {})
    config = summary.get("config", {})
    manifest_games = int(manifest.get("config", {}).get("games", 0) or 0)
    expected_games = args.expected_games or manifest_games
    succeeded = int(totals.get("succeeded", 0) or 0)
    failed = int(totals.get("failed", 0) or 0)
    timed_out = int(totals.get("timed_out", 0) or 0)
    worker_crashes = int(totals.get("worker_crashes", 0) or 0)
    expected_in_summary = int(totals.get("expected_games", config.get("games", 0)) or 0)
    issue_count = failed + timed_out + worker_crashes

    if expected_in_summary != expected_games:
        reporter.fail(f"summary expected_games={expected_in_summary}; expected {expected_games}")
    elif succeeded != expected_games:
        reporter.fail(f"summary succeeded={succeeded}; expected {expected_games}")
    elif issue_count:
        reporter.fail(f"summary has {issue_count} failed/timed out/crashed game(s)")
    else:
        reporter.ok(f"merged summary has {compact(succeeded)} successful game(s) and no run failures")

    metadata = summary.get("metadata", {})
    if not isinstance(metadata, dict):
        reporter.fail("summary missing metadata object")
    else:
        if metadata.get("run_kind") != "merge":
            reporter.fail(f"summary metadata.run_kind is {metadata.get('run_kind')!r}, expected 'merge'")
        elif int(metadata.get("input_count", 0) or 0) != len(manifest.get("shards", [])):
            reporter.fail(
                f"summary metadata.input_count={metadata.get('input_count')}; "
                f"expected {len(manifest.get('shards', []))}"
            )
        elif not metadata.get("command"):
            reporter.fail("summary metadata missing captured command")
        elif not metadata.get("out_dir"):
            reporter.fail("summary metadata missing output directory")
        else:
            reporter.ok("summary metadata captures merge provenance")
        git = metadata.get("git", {})
        if isinstance(git, dict) and git.get("dirty"):
            reporter.warn("summary was generated from a dirty git checkout")

    strategy = summary.get("strategy", {})
    if not isinstance(strategy, dict):
        reporter.fail("summary missing strategy object")
    else:
        hero_tiers = strategy.get("hero_tiers")
        comp_lines = strategy.get("composition_lines")
        if not isinstance(hero_tiers, list) or not hero_tiers:
            reporter.fail("summary strategy.hero_tiers is missing or empty")
        elif not isinstance(comp_lines, list) or not comp_lines:
            reporter.fail("summary strategy.composition_lines is missing or empty")
        else:
            reporter.ok(
                f"summary strategy includes {len(hero_tiers)} hero tier row(s) and "
                f"{len(comp_lines)} comp line row(s)"
            )

    real_only = bool(config.get("real_only") or manifest.get("config", {}).get("real_only") or args.real_only)
    if real_only:
        fake_summary_ids = inactive_ids(
            list(config.get("hero_ids", []) or [])
            + [row.get("hero_id", "") for row in summary.get("heroes", []) if isinstance(row, dict)]
        )
        fake_summary_names = sorted(
            {
                str(row.get("name", ""))
                for row in summary.get("heroes", [])
                if isinstance(row, dict) and str(row.get("name", "")).startswith("Example ")
            }
        )
        if not bool(config.get("real_only")):
            reporter.fail("summary config.real_only is not true")
        elif fake_summary_ids:
            reporter.fail(f"real-only summary includes inactive/test hero IDs: {', '.join(fake_summary_ids)}")
        elif fake_summary_names:
            reporter.fail(f"real-only summary includes example hero names: {', '.join(fake_summary_names)}")
        else:
            reporter.ok("real-only summary excludes inactive/test heroes")

    return summary


def validate_html(html_path: Path, args: argparse.Namespace, reporter: Reporter) -> None:
    if not html_path.exists():
        message = f"merged HTML report missing: {html_path}"
        if args.allow_incomplete:
            reporter.warn(message)
        else:
            reporter.fail(message)
        return
    try:
        html_text = html_path.read_text(encoding="utf-8")
    except OSError as exc:
        reporter.fail(f"merged HTML report unreadable: {exc}")
        return
    required = [
        "Strategy Summary",
        "Hero Tier List",
        "Comp Lines",
        "Provenance",
        "Hero Results",
        "Composition Results",
    ]
    missing = [text for text in required if text not in html_text]
    if missing:
        reporter.fail(f"merged HTML report missing section marker(s): {', '.join(missing)}")
    else:
        reporter.ok("merged HTML report includes strategy, provenance, hero, and composition sections")


def validate_app_exports(
    app_dir: Path,
    summary: dict[str, Any] | None,
    manifest: dict[str, Any],
    status: dict[str, Any],
    args: argparse.Namespace,
    reporter: Reporter,
) -> None:
    if not app_dir.exists():
        reporter.fail(f"app directory missing: {app_dir}")
        return
    index_path = app_dir / "index.html"
    app_js_path = app_dir / "app.js"
    if not index_path.exists() or not app_js_path.exists():
        reporter.fail(f"app directory does not look like prototype folder: {app_dir}")
        return

    paths = {kind: app_dir / filename for kind, filename in APP_FILENAMES.items()}
    missing = [str(path) for path in paths.values() if not path.exists()]
    if missing:
        reporter.fail(f"app export missing file(s): {', '.join(missing)}")
        return

    try:
        app_summary = read_json_object(paths["summary"])
        app_plan = read_json_object(paths["plan"])
        app_status = read_json_object(paths["status"])
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        reporter.fail(f"app export unreadable: {exc}")
        return

    if summary is not None:
        source_generated = summary.get("metadata", {}).get("generated_at")
        app_generated = app_summary.get("metadata", {}).get("generated_at")
        source_games = int(summary.get("totals", {}).get("expected_games", 0) or 0)
        app_games = int(app_summary.get("totals", {}).get("expected_games", 0) or 0)
        if app_games != source_games or app_generated != source_generated:
            reporter.fail("app benchmark-summary.json does not match the merged summary")
        else:
            reporter.ok("app benchmark-summary.json matches merged summary identity")

    manifest_games = int(manifest.get("config", {}).get("games", 0) or 0)
    app_plan_games = int(app_plan.get("config", {}).get("games", 0) or 0)
    app_status_games = int(app_status.get("summary", {}).get("planned_games", 0) or 0)
    status_generated = status.get("generated_at")
    app_status_generated = app_status.get("generated_at")
    if app_plan_games != manifest_games:
        reporter.fail(f"app benchmark-plan.json plans {app_plan_games}; expected {manifest_games}")
    elif app_status_games != manifest_games:
        reporter.fail(f"app benchmark-status.json plans {app_status_games}; expected {manifest_games}")
    elif app_status_generated != status_generated:
        reporter.warn("app benchmark-status.json is stale relative to live status scan")
    else:
        reporter.ok("app plan/status exports match the benchmark plan")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Validate final HSBRSIM benchmark artifacts before trusting/exporting results.")
    parser.add_argument("plan", type=Path, help="Plan directory or manifest.json")
    parser.add_argument("--summary", type=Path, default=None, help="Override merged summary.json path")
    parser.add_argument("--html", type=Path, default=None, help="Override merged HTML report path")
    parser.add_argument("--status", type=Path, default=None, help="Optional status.json path to compare with live status")
    parser.add_argument("--app-dir", type=Path, default=None, help="Prototype app directory to validate exported artifacts")
    parser.add_argument("--expected-games", type=int, default=None)
    parser.add_argument("--real-only", action="store_true", help="Require real-only manifest and summary with no EXAMPLE/TOKEN/BGDUO heroes")
    parser.add_argument("--allow-incomplete", action="store_true", help="Warn instead of failing when the run is not merged/final yet")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    reporter = Reporter()
    try:
        manifest = read_manifest(args.plan)
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        reporter.fail(f"manifest unreadable: {exc}")
        reporter.print()
        return 1

    validate_plan_shape(manifest, args, reporter)
    status = live_status(manifest, args)
    validate_status_export(status, args.allow_incomplete, reporter)

    status_path = args.status or default_status_path(args.plan)
    if status_path.exists():
        try:
            disk_status = read_json_object(status_path)
            if disk_status.get("summary", {}).get("succeeded_games") != status.get("summary", {}).get("succeeded_games"):
                reporter.warn("status.json on disk is stale relative to live shard scan")
            else:
                reporter.ok("status.json on disk matches live succeeded-game count")
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            reporter.warn(f"status.json on disk is unreadable: {exc}")
    elif not args.allow_incomplete:
        reporter.fail(f"status.json missing: {status_path}")
    else:
        reporter.warn(f"status.json missing: {status_path}")

    summary = validate_summary(args.summary or default_summary_path(args.plan), manifest, args, reporter)
    validate_html(args.html or default_html_path(args.plan), args, reporter)
    if args.app_dir is not None:
        validate_app_exports(args.app_dir, summary, manifest, status, args, reporter)

    reporter.print()
    return 1 if reporter.failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
