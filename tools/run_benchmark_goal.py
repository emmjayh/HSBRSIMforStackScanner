from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_json(path: Path) -> dict[str, Any]:
    with path.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{path} did not contain a JSON object")
    return value


def write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")


def plan_root(path: Path) -> Path:
    return path.parent if path.is_file() else path


def manifest_path(path: Path) -> Path:
    root = plan_root(path)
    candidate = root / "manifest.json"
    return path if path.is_file() else candidate


def load_manifest(path: Path) -> dict[str, Any]:
    manifest = read_json(manifest_path(path))
    if not isinstance(manifest.get("shards"), list):
        raise ValueError(f"{manifest_path(path)} is missing a shards array")
    return manifest


def quote_cmd(args: list[str]) -> str:
    return subprocess.list2cmdline([str(arg) for arg in args])


def run_command(args: list[str], cwd: Path, log_path: Path | None = None) -> None:
    print(quote_cmd(args), flush=True)
    if log_path is None:
        result = subprocess.run(args, cwd=cwd)
    else:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(f"\n[{utc_now()}] {quote_cmd(args)}\n")
            handle.flush()
            result = subprocess.run(args, cwd=cwd, stdout=handle, stderr=subprocess.STDOUT)
    if result.returncode != 0:
        raise RuntimeError(f"command exited {result.returncode}: {quote_cmd(args)}")


def shard_summary_path(shard: dict[str, Any]) -> Path:
    return Path(shard["out_dir"]) / "summary.json"


def scan_plan(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    finished_shards = 0
    succeeded = 0
    timed_out = 0
    failed = 0
    worker_crashes = 0
    invalid = []
    in_progress = []

    for shard in manifest["shards"]:
        expected = int(shard["games"])
        summary_path = shard_summary_path(shard)
        games_path = Path(shard["out_dir"]) / "games.jsonl"
        if not summary_path.exists():
            if games_path.exists():
                try:
                    rows = sum(1 for _ in games_path.open("r", encoding="utf-8"))
                except OSError:
                    rows = -1
                in_progress.append({"id": shard["id"], "rows": rows})
            continue

        try:
            totals = read_json(summary_path).get("totals", {})
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            invalid.append({"id": shard["id"], "error": str(exc)})
            continue

        finished = int(totals.get("finished", 0) or 0)
        if finished == expected:
            finished_shards += 1
        else:
            invalid.append({"id": shard["id"], "error": f"finished {finished}/{expected}"})
        succeeded += int(totals.get("succeeded", 0) or 0)
        timed_out += int(totals.get("timed_out", 0) or 0)
        failed += int(totals.get("failed", 0) or 0)
        worker_crashes += int(totals.get("worker_crashes", 0) or 0)

    planned_shards = len(manifest["shards"])
    planned_games = int(manifest.get("config", {}).get("games", 0) or 0)
    return {
        "plan": str(root),
        "planned_shards": planned_shards,
        "finished_shards": finished_shards,
        "planned_games": planned_games,
        "succeeded": succeeded,
        "timed_out": timed_out,
        "failed": failed,
        "worker_crashes": worker_crashes,
        "invalid": invalid,
        "in_progress": in_progress[:20],
        "complete": finished_shards == planned_shards and not invalid,
    }


def wait_for_plan(root: Path, manifest: dict[str, Any], poll_seconds: int, status_path: Path) -> dict[str, Any]:
    while True:
        scan = scan_plan(root, manifest)
        write_json(status_path, {"generated_at": utc_now(), "stage": "waiting", **scan})
        print(
            f"{utc_now()} {root.name}: {scan['finished_shards']}/{scan['planned_shards']} shards, "
            f"{scan['succeeded']}/{scan['planned_games']} successful, "
            f"timeouts={scan['timed_out']} failed={scan['failed']} crashes={scan['worker_crashes']}",
            flush=True,
        )
        if scan["complete"]:
            return scan
        time.sleep(poll_seconds)


def merge_plan(repo_root: Path, root: Path, manifest: dict[str, Any], out_dir: Path | None = None) -> Path:
    output = out_dir or root / "merged"
    inputs = [str(shard_summary_path(shard).parent) for shard in manifest["shards"]]
    slow_limit = str(int(manifest.get("config", {}).get("slow_limit", 50) or 50))
    run_command(
        [
            sys.executable,
            "tools\\merge_benchmarks.py",
            *inputs,
            "--out-dir",
            str(output),
            "--slow-limit",
            slow_limit,
        ],
        cwd=repo_root,
        log_path=root / "merge_goal.log",
    )
    return output


def build_plan_args(base_manifest: dict[str, Any], games: int, seed_start: int, out_dir: Path) -> list[str]:
    config = base_manifest["config"]
    args = [
        sys.executable,
        "tools\\plan_benchmark.py",
        "--games",
        str(games),
        "--seed-start",
        str(seed_start),
        "--shard-size",
        str(config.get("shard_size", 1000)),
        "--workers",
        str(config.get("workers_per_shard", 12)),
        "--max-turns",
        str(config.get("max_turns", 20)),
        "--game-timeout-seconds",
        str(config.get("game_timeout_seconds", 45.0)),
        "--out-dir",
        str(out_dir),
        "--python",
        str(base_manifest.get("python", Path(".venv") / "Scripts" / "python.exe")),
        "--hero-selection",
        str(config.get("hero_selection", "sample")),
        "--policy",
        str(config.get("policy", "strategic")),
        "--progress-every",
        str(config.get("progress_every", 250)),
        "--slow-limit",
        str(config.get("slow_limit", 50)),
        "--machines",
        "1",
        "--machine-rate",
        str(base_manifest.get("execution", {}).get("machine_rate", 1.7)),
    ]
    if config.get("policy_weights_file"):
        args.extend(["--policy-weights", str(config["policy_weights_file"])])
    if config.get("hero_pool_file"):
        args.extend(["--hero-pool-file", str(config["hero_pool_file"])])
    if config.get("hero_selection") == "fixed" and config.get("hero_ids"):
        args.append("--hero-ids")
        args.extend(str(hero_id) for hero_id in config["hero_ids"])
    if config.get("real_only"):
        args.append("--real-only")
    if not bool(config.get("apply_anomaly", True)):
        args.append("--no-anomaly")
    if config.get("include_board_cards"):
        args.append("--include-board-cards")
    if not bool(config.get("record_decisions", True)):
        args.append("--no-decisions")
    if config.get("keep_jsonl"):
        args.append("--keep-jsonl")
    return args


def powershell_exe() -> str:
    return shutil.which("pwsh") or shutil.which("powershell") or "pwsh"


def run_plan(repo_root: Path, root: Path, manifest: dict[str, Any], runners: int = 1) -> None:
    script = Path(manifest["paths"]["run_script"])
    shard_count = len(manifest["shards"])
    runner_count = min(max(1, runners), shard_count)
    machine_rate = str(manifest.get("execution", {}).get("machine_rate", 1.7))
    if runner_count == 1:
        run_command(
            [
                powershell_exe(),
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script),
                "-StartShard",
                "1",
                "-EndShard",
                str(shard_count),
                "-Machines",
                "1",
                "-MachineRate",
                machine_rate,
            ],
            cwd=repo_root,
            log_path=root / "run_goal.log",
        )
        return

    processes: list[tuple[int, int, subprocess.Popen[bytes], Any]] = []
    shards_per_runner = math.ceil(shard_count / runner_count)
    for index in range(runner_count):
        start_shard = index * shards_per_runner + 1
        end_shard = min(shard_count, (index + 1) * shards_per_runner)
        if start_shard > end_shard:
            continue
        log_path = root / f"run_goal_{start_shard:05d}_{end_shard:05d}.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handle = log_path.open("a", encoding="utf-8")
        command = [
            powershell_exe(),
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(script),
            "-StartShard",
            str(start_shard),
            "-EndShard",
            str(end_shard),
            "-Machines",
            "1",
            "-MachineRate",
            machine_rate,
        ]
        handle.write(f"\n[{utc_now()}] {quote_cmd(command)}\n")
        handle.flush()
        print(quote_cmd(command), flush=True)
        processes.append(
            (
                start_shard,
                end_shard,
                subprocess.Popen(command, cwd=repo_root, stdout=handle, stderr=subprocess.STDOUT),
                handle,
            )
        )

    failures = []
    for start_shard, end_shard, process, handle in processes:
        returncode = process.wait()
        handle.close()
        if returncode != 0:
            failures.append(f"{start_shard}-{end_shard} exited {returncode}")
    if failures:
        raise RuntimeError("; ".join(failures))


def read_summary(path: Path) -> dict[str, Any]:
    return read_json(path / "summary.json" if path.is_dir() else path)


def next_topup_games(deficit: int, success_rate: float, shard_size: int) -> int:
    effective_rate = min(0.995, max(0.50, success_rate))
    planned = math.ceil((deficit / effective_rate) * 1.08)
    return max(shard_size, math.ceil(planned / shard_size) * shard_size)


def existing_topup_roots(goal_dir: Path) -> list[Path]:
    topups_dir = goal_dir / "topups"
    if not topups_dir.exists():
        return []
    return sorted(path for path in topups_dir.glob("topup-*") if (path / "manifest.json").exists())


def final_merge(repo_root: Path, merged_roots: list[Path], goal_dir: Path, slow_limit: int) -> Path:
    final_dir = goal_dir / "merged"
    run_command(
        [
            sys.executable,
            "tools\\merge_benchmarks.py",
            *[str(path) for path in merged_roots],
            "--out-dir",
            str(final_dir),
            "--slow-limit",
            str(slow_limit),
        ],
        cwd=repo_root,
        log_path=goal_dir / "final_merge.log",
    )
    return final_dir


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run and top up an HSBRSIM benchmark until it has enough successful games.")
    parser.add_argument("plan", type=Path, help="Existing plan directory or manifest.json")
    parser.add_argument("--target-succeeded", type=int, default=200_000)
    parser.add_argument("--out-dir", type=Path, default=None)
    parser.add_argument("--poll-seconds", type=int, default=120)
    parser.add_argument("--max-topups", type=int, default=10)
    parser.add_argument("--topup-runners", type=int, default=2)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repo_root = Path.cwd()
    base_root = plan_root(args.plan)
    base_manifest = load_manifest(base_root)
    goal_dir = args.out_dir or base_root.parent / f"{base_root.name}-goal-{args.target_succeeded}"
    goal_dir.mkdir(parents=True, exist_ok=True)
    status_path = goal_dir / "goal_status.json"

    runs: list[tuple[Path, dict[str, Any]]] = [(base_root, base_manifest)]
    for topup_root in existing_topup_roots(goal_dir):
        runs.append((topup_root, load_manifest(topup_root)))

    topups_created = max(0, len(runs) - 1)
    topup_index = topups_created
    seed_start = max(int(manifest["config"]["seed_end_exclusive"]) for _, manifest in runs)
    slow_limit = int(base_manifest.get("config", {}).get("slow_limit", 50) or 50)

    while True:
        merged_roots: list[Path] = []
        for root, manifest in runs:
            wait_for_plan(root, manifest, args.poll_seconds, status_path)
            merged_roots.append(merge_plan(repo_root, root, manifest))

        final_dir = final_merge(repo_root, merged_roots, goal_dir, slow_limit)
        summary = read_summary(final_dir)
        totals = summary.get("totals", {})
        succeeded = int(totals.get("succeeded", 0) or 0)
        finished = int(totals.get("finished", 0) or 0)
        timed_out = int(totals.get("timed_out", 0) or 0)
        failed = int(totals.get("failed", 0) or 0)
        success_rate = succeeded / finished if finished else 0.95
        write_json(
            status_path,
            {
                "generated_at": utc_now(),
                "stage": "merged",
                "target_succeeded": args.target_succeeded,
                "succeeded": succeeded,
                "finished": finished,
                "timed_out": timed_out,
                "failed": failed,
                "success_rate": success_rate,
                "final_dir": str(final_dir),
                "runs": [str(root) for root, _ in runs],
            },
        )
        print(
            f"{utc_now()} merged: succeeded={succeeded} finished={finished} "
            f"timeouts={timed_out} failed={failed} target={args.target_succeeded}",
            flush=True,
        )
        if succeeded >= args.target_succeeded:
            print(f"goal reached: {final_dir}", flush=True)
            return 0

        if topups_created >= args.max_topups:
            raise RuntimeError(f"target was not reached after {args.max_topups} top-up runs")

        deficit = args.target_succeeded - succeeded
        shard_size = int(base_manifest.get("config", {}).get("shard_size", 1000) or 1000)
        games = next_topup_games(deficit, success_rate, shard_size)
        topup_index += 1
        topups_created += 1
        topup_root = goal_dir / "topups" / f"topup-{topup_index:03d}"
        print(
            f"{utc_now()} planning top-up: deficit={deficit} success_rate={success_rate:.4f} "
            f"games={games} seed_start={seed_start}",
            flush=True,
        )
        run_command(build_plan_args(base_manifest, games, seed_start, topup_root), cwd=repo_root, log_path=goal_dir / "plan_topups.log")
        topup_manifest = load_manifest(topup_root)
        runs.append((topup_root, topup_manifest))
        seed_start = int(topup_manifest["config"]["seed_end_exclusive"])
        run_plan(repo_root, topup_root, topup_manifest, runners=args.topup_runners)


if __name__ == "__main__":
    raise SystemExit(main())
