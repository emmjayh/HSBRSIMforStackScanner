from __future__ import annotations

import argparse
import csv
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


FAST_META_RATE = 28.59
FULL_DECISION_RATE = 15.31


def compact_number(value: int | float) -> str:
    number = float(value or 0)
    if abs(number) >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    if abs(number) >= 1_000:
        return f"{number / 1_000:.1f}k"
    if number.is_integer():
        return str(int(number))
    return f"{number:.2f}"


def format_duration(seconds: float) -> str:
    if seconds <= 0:
        return "n/a"
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{sec}s")
    return " ".join(parts)


def manifest_path(plan: Path) -> Path:
    return plan if plan.is_file() else plan / "manifest.json"


def read_manifest(plan: Path) -> dict[str, Any]:
    path = manifest_path(plan)
    with path.open("r", encoding="utf-8") as handle:
        manifest = json.load(handle)
    if not isinstance(manifest, dict):
        raise ValueError(f"{path} did not contain a JSON object")
    if not isinstance(manifest.get("shards"), list):
        raise ValueError(f"{path} is missing a shards array")
    return manifest


def read_shard_status(shard: dict[str, Any]) -> dict[str, Any]:
    summary_path = Path(shard["out_dir"]) / "summary.json"
    status = {
        "state": "pending",
        "finished": 0,
        "succeeded": 0,
        "failed": 0,
        "timed_out": 0,
        "worker_crashes": 0,
        "games_per_second": 0.0,
        "wall_seconds": 0.0,
        "avg_game_seconds": 0.0,
        "total_game_seconds": 0.0,
        "summary_path": str(summary_path),
    }
    if not summary_path.exists():
        return status

    try:
        with summary_path.open("r", encoding="utf-8") as handle:
            summary = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        status["state"] = "invalid_summary"
        status["error"] = str(exc)
        return status

    totals = summary.get("totals", {})
    status.update(
        {
            "finished": int(totals.get("finished", 0)),
            "succeeded": int(totals.get("succeeded", 0)),
            "failed": int(totals.get("failed", 0)),
            "timed_out": int(totals.get("timed_out", 0)),
            "worker_crashes": int(totals.get("worker_crashes", 0)),
            "games_per_second": float(totals.get("games_per_second", 0.0)),
            "wall_seconds": float(totals.get("wall_seconds", 0.0)),
            "avg_game_seconds": float(totals.get("avg_game_seconds", 0.0)),
            "total_game_seconds": float(totals.get("total_game_seconds", 0.0)),
        }
    )
    if (
        status["succeeded"] == int(shard["games"])
        and status["failed"] == 0
        and status["timed_out"] == 0
        and status["worker_crashes"] == 0
    ):
        status["state"] = "complete"
    elif status["finished"] > 0:
        status["state"] = "needs_review"
    return status


def build_live_shards(manifest: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for shard in manifest["shards"]:
        status = read_shard_status(shard)
        rows.append({**shard, "status": status})
    return rows


def measured_rate_for_manifest(manifest: dict[str, Any]) -> float:
    record_decisions = manifest.get("config", {}).get("record_decisions", True)
    return FAST_META_RATE if record_decisions is False else FULL_DECISION_RATE


def summarize(manifest: dict[str, Any], shards: list[dict[str, Any]], args: argparse.Namespace) -> dict[str, Any]:
    config = manifest.get("config", {})
    planned_games = int(config.get("games") or manifest.get("totals", {}).get("planned_games") or 0)
    planned_shards = len(shards)
    complete = [row for row in shards if row["status"]["state"] == "complete"]
    review = [row for row in shards if row["status"]["state"] not in {"pending", "complete"}]
    pending = [row for row in shards if row["status"]["state"] == "pending"]
    succeeded = sum(int(row["status"]["succeeded"]) for row in shards)
    issues = sum(
        int(row["status"]["failed"]) + int(row["status"]["timed_out"]) + int(row["status"]["worker_crashes"])
        for row in shards
    )
    observed_wall = sum(
        float(row["status"]["wall_seconds"])
        for row in shards
        if row["status"]["succeeded"] > 0 and row["status"]["wall_seconds"] > 0
    )
    observed_rate = succeeded / observed_wall if observed_wall > 0 else 0.0
    machine_rate = args.machine_rate or observed_rate or measured_rate_for_manifest(manifest)
    required_rate = planned_games / (args.target_hours * 3600)
    capacity_rate = args.machines * machine_rate
    remaining_games = max(0, planned_games - succeeded)
    estimated_remaining_seconds = remaining_games / capacity_rate if capacity_rate > 0 else 0.0
    merge_ready = len(complete) == planned_shards and not review and issues == 0

    return {
        "plan": str(manifest_path(args.plan)),
        "generated_at": args.generated_at,
        "run_mode": "fast_hero_comp" if config.get("record_decisions", True) is False else "decision_capture",
        "planned_games": planned_games,
        "planned_shards": planned_shards,
        "complete_shards": len(complete),
        "review_shards": len(review),
        "pending_shards": len(pending),
        "succeeded_games": succeeded,
        "remaining_games": remaining_games,
        "issue_count": issues,
        "observed_games_per_second": observed_rate,
        "machine_count": args.machines,
        "machine_rate": machine_rate,
        "required_games_per_second": required_rate,
        "capacity_games_per_second": capacity_rate,
        "estimated_remaining_wall_seconds": estimated_remaining_seconds,
        "merge_ready": merge_ready,
    }


def machine_assignments(shards: list[dict[str, Any]], machines: int) -> list[dict[str, Any]]:
    planned_shards = len(shards)
    per_machine = math.ceil(planned_shards / machines) if machines > 0 else planned_shards
    assignments = []
    for index in range(machines):
        start = index * per_machine
        end = min(planned_shards, (index + 1) * per_machine)
        if start >= planned_shards:
            break
        rows = shards[start:end]
        assignments.append(
            {
                "machine": index + 1,
                "start_shard": rows[0]["index"],
                "end_shard": rows[-1]["index"],
                "start_id": rows[0]["id"],
                "end_id": rows[-1]["id"],
                "planned_games": sum(int(row["games"]) for row in rows),
                "complete_shards": sum(1 for row in rows if row["status"]["state"] == "complete"),
                "review_shards": sum(1 for row in rows if row["status"]["state"] not in {"pending", "complete"}),
                "pending_shards": sum(1 for row in rows if row["status"]["state"] == "pending"),
                "succeeded_games": sum(int(row["status"]["succeeded"]) for row in rows),
            }
        )
    return assignments


def write_csv(path: Path, assignments: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(assignments[0].keys()) if assignments else [])
        writer.writeheader()
        writer.writerows(assignments)


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def build_status_export(manifest: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    args.generated_at = getattr(args, "generated_at", None) or utc_timestamp()
    shards = build_live_shards(manifest)
    summary = summarize(manifest, shards, args)
    assignments = machine_assignments(shards, args.machines)
    return {"generated_at": args.generated_at, "summary": summary, "machines": assignments}


def render_text(summary: dict[str, Any], assignments: list[dict[str, Any]], manifest: dict[str, Any]) -> str:
    lines = [
        f"Plan: {summary['plan']}",
        f"Status generated: {summary['generated_at']}",
        f"Mode: {summary['run_mode']}",
        (
            "Progress: "
            f"{summary['complete_shards']}/{summary['planned_shards']} shards complete, "
            f"{compact_number(summary['succeeded_games'])}/{compact_number(summary['planned_games'])} games, "
            f"{summary['review_shards']} review, {summary['pending_shards']} pending"
        ),
        (
            "Rate: "
            f"required {summary['required_games_per_second']:.2f}/s, "
            f"capacity {summary['capacity_games_per_second']:.2f}/s "
            f"({summary['machine_count']} x {summary['machine_rate']:.2f}/s)"
        ),
        f"ETA remaining: {format_duration(summary['estimated_remaining_wall_seconds'])}",
        f"Merge ready: {'yes' if summary['merge_ready'] else 'no'}",
    ]
    paths = manifest.get("paths", {})
    if paths.get("run_script"):
        lines.append(f"Run script: & {paths['run_script']}")
    if paths.get("merge_script"):
        lines.append(f"Merge script: & {paths['merge_script']}")
    lines.append("")
    lines.append("Machine assignments:")
    for row in assignments:
        lines.append(
            f"  Machine {row['machine']}: shards {row['start_shard']}-{row['end_shard']} "
            f"({row['start_id']}..{row['end_id']}), "
            f"{row['complete_shards']} complete, {row['review_shards']} review, {row['pending_shards']} pending"
        )
    return "\n".join(lines)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Inspect an HSBRSIM benchmark shard plan.")
    parser.add_argument("plan", type=Path, help="Plan directory or manifest.json")
    parser.add_argument("--machines", type=int, default=None)
    parser.add_argument("--target-hours", type=float, default=None)
    parser.add_argument("--machine-rate", type=float, default=None, help="Override games/sec per machine")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    parser.add_argument("--out-json", type=Path, default=None)
    parser.add_argument("--out-csv", type=Path, default=None)
    return parser.parse_args()


def apply_manifest_defaults(args: argparse.Namespace, manifest: dict[str, Any]) -> None:
    execution = manifest.get("execution", {})
    if args.machines is None:
        args.machines = int(execution.get("machines") or 5)
    if args.target_hours is None:
        args.target_hours = float(execution.get("target_hours") or 48.0)
    if args.machine_rate is None:
        args.machine_rate = float(execution.get("machine_rate") or 0.0)


def main() -> int:
    args = parse_args()
    manifest = read_manifest(args.plan)
    apply_manifest_defaults(args, manifest)
    if args.machines <= 0:
        raise SystemExit("--machines must be greater than zero")
    if args.target_hours <= 0:
        raise SystemExit("--target-hours must be greater than zero")
    if args.machine_rate < 0:
        raise SystemExit("--machine-rate must be zero or greater")

    output = build_status_export(manifest, args)
    summary = output["summary"]
    assignments = output["machines"]

    if args.out_json is not None:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(json.dumps(output, indent=2, sort_keys=True), encoding="utf-8")
    if args.out_csv is not None:
        write_csv(args.out_csv, assignments)

    if args.json:
        print(json.dumps(output, indent=2, sort_keys=True))
    else:
        print(render_text(summary, assignments, manifest))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
