from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path
from typing import Any

from benchmark_status import apply_manifest_defaults, build_status_export, read_manifest, write_csv


APP_FILENAMES = {
    "summary": "benchmark-summary.json",
    "plan": "benchmark-plan.json",
    "status": "benchmark-status.json",
}


def plan_manifest_path(plan: Path) -> Path:
    return plan if plan.is_file() else plan / "manifest.json"


def plan_root_from_manifest(manifest_path: Path) -> Path:
    return manifest_path.parent


def read_json_object(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def validate_summary(path: Path) -> None:
    summary = read_json_object(path)
    if not isinstance(summary.get("totals"), dict):
        raise ValueError(f"{path} missing totals object")
    if not isinstance(summary.get("heroes"), list):
        raise ValueError(f"{path} missing heroes array")


def validate_manifest(path: Path) -> None:
    manifest = read_json_object(path)
    if not isinstance(manifest.get("config"), dict):
        raise ValueError(f"{path} missing config object")
    if not isinstance(manifest.get("totals"), dict):
        raise ValueError(f"{path} missing totals object")
    if not isinstance(manifest.get("shards"), list):
        raise ValueError(f"{path} missing shards array")


def validate_status(path: Path) -> None:
    status = read_json_object(path)
    if not isinstance(status.get("generated_at"), str):
        raise ValueError(f"{path} missing generated_at timestamp")
    if not isinstance(status.get("summary"), dict):
        raise ValueError(f"{path} missing summary object")
    if not isinstance(status.get("machines"), list):
        raise ValueError(f"{path} missing machines array")


def refresh_status(plan: Path, status_path: Path, dry_run: bool) -> None:
    manifest = read_manifest(plan)
    args = argparse.Namespace(plan=plan, machines=None, target_hours=None, machine_rate=None)
    apply_manifest_defaults(args, manifest)
    output = build_status_export(manifest, args)
    csv_path = Path(manifest.get("paths", {}).get("status_csv") or status_path.with_name("machine-assignments.csv"))
    if dry_run:
        print(f"would refresh status export {status_path}")
        print(f"would refresh machine assignments {csv_path}")
        return
    status_path.parent.mkdir(parents=True, exist_ok=True)
    status_path.write_text(json.dumps(output, indent=2, sort_keys=True), encoding="utf-8")
    write_csv(csv_path, output["machines"])
    print(f"refreshed {status_path}")
    print(f"refreshed {csv_path}")


def infer_sources(args: argparse.Namespace) -> dict[str, Path | None]:
    manifest_path = plan_manifest_path(args.plan)
    root = plan_root_from_manifest(manifest_path)
    return {
        "summary": args.summary or root / "merged" / "summary.json",
        "plan": manifest_path,
        "status": args.status or root / "status.json",
    }


def copy_artifact(source: Path, destination: Path, dry_run: bool) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if dry_run:
        print(f"would copy {source} -> {destination}")
        return
    shutil.copy2(source, destination)
    print(f"copied {source} -> {destination}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Export HSBRSIM benchmark artifacts for the Tier 7 Replacement prototype.")
    parser.add_argument("plan", type=Path, help="Plan directory or manifest.json")
    parser.add_argument("--app-dir", type=Path, required=True, help="Directory containing the prototype app files")
    parser.add_argument("--summary", type=Path, default=None, help="Override merged summary.json path")
    parser.add_argument("--status", type=Path, default=None, help="Override benchmark_status.py JSON path")
    parser.add_argument("--allow-missing-summary", action="store_true", help="Export plan/status even before merge creates a summary")
    parser.add_argument("--dry-run", action="store_true")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    sources = infer_sources(args)
    if args.status is None:
        refresh_status(args.plan, sources["status"], args.dry_run)

    validators = {
        "summary": validate_summary,
        "plan": validate_manifest,
        "status": validate_status,
    }
    for kind, source in sources.items():
        if source is None:
            continue
        if kind == "summary" and args.allow_missing_summary and not source.exists():
            print(f"skipping missing summary: {source}")
            continue
        if not source.exists():
            raise FileNotFoundError(source)
        validators[kind](source)
        copy_artifact(source, args.app_dir / APP_FILENAMES[kind], args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
