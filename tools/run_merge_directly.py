"""
Merge a benchmark plan without depending on a long-running supervisor process.

The script reads a benchmark manifest, resolves the shard output directories,
and invokes tools/merge_benchmarks.py. Paths default to this repository instead
of a machine-specific drive layout.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PLAN_DIR = REPO_ROOT / "benchmark_runs" / "strategy-200k-trained-noanomaly"


def resolve_under_repo(repo: Path, path: str | Path) -> Path:
    candidate = Path(path)
    return candidate if candidate.is_absolute() else repo / candidate


def run_merge(repo: Path, inputs: list[Path], out_dir: Path, slow_limit: int, timeout: int) -> None:
    cmd = [
        sys.executable,
        str(repo / "tools" / "merge_benchmarks.py"),
        *(str(path) for path in inputs),
        "--out-dir",
        str(out_dir),
        "--slow-limit",
        str(slow_limit),
    ]
    print(f"[merge] inputs: {len(inputs)}")
    print(f"[merge] out_dir: {out_dir}")
    result = subprocess.run(cmd, cwd=str(repo), capture_output=True, text=True, timeout=timeout)
    print(f"[merge] exit: {result.returncode}")
    if result.stdout:
        print("--- stdout (last 30 lines) ---")
        for line in result.stdout.splitlines()[-30:]:
            print(line)
    if result.stderr:
        print("--- stderr (last 30 lines) ---")
        for line in result.stderr.splitlines()[-30:]:
            print(line)
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def print_summary(summary_path: Path, label: str, target_succeeded: int | None) -> None:
    if not summary_path.exists():
        raise SystemExit(f"[{label}] summary.json was not created: {summary_path}")
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    totals = summary["totals"]
    print(f"\n[{label}] summary:")
    print(f"  succeeded: {totals['succeeded']}")
    print(f"  timed_out: {totals['timed_out']}")
    print(f"  finished: {totals['finished']}")
    if target_succeeded is not None:
        print(f"  needs_topup: {max(0, target_succeeded - totals['succeeded'])}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Merge an HSBRSIM benchmark manifest.")
    parser.add_argument("--repo", type=Path, default=REPO_ROOT)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_PLAN_DIR / "manifest.json")
    parser.add_argument("--base-out", type=Path, default=None)
    parser.add_argument(
        "--goal-out",
        type=Path,
        default=None,
        help="Optional second output directory that merges the base merged output.",
    )
    parser.add_argument("--slow-limit", type=int, default=50)
    parser.add_argument("--target-succeeded", type=int, default=200_000)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo = args.repo.resolve()
    manifest_path = resolve_under_repo(repo, args.manifest)
    base_out = args.base_out or manifest_path.parent / "merged"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    inputs = [resolve_under_repo(repo, shard["out_dir"]) for shard in manifest["shards"]]

    run_merge(repo, inputs, base_out, args.slow_limit, timeout=1800)
    print_summary(base_out / "summary.json", "merge_base", target_succeeded=None)

    if args.goal_out is not None:
        goal_out = resolve_under_repo(repo, args.goal_out)
        run_merge(repo, [base_out], goal_out, args.slow_limit, timeout=600)
        print_summary(goal_out / "summary.json", "final_merge", args.target_succeeded)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
