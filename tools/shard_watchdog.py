"""
Shard watchdog — auto-detects and recovers stuck shards in a benchmark run.

A shard is "stuck" if:
  - it has a games.jsonl but no summary.json, AND
  - the games.jsonl mtime is older than --threshold-min minutes, AND
  - the row count is below the shard's expected total (typically 1000)

When a stuck shard is found, the watchdog:
  1. Identifies the worker python processes for that shard by matching the
     shard's out_dir in their command line.
  2. Sends a soft TerminateProcess (Stop-Process without -Force); waits up to
     10s for clean exit; force-kills if still alive.
  3. Calls recover_stuck_shard.py to build a synthetic summary.json from the
     partial games.jsonl, treating the unaccounted games as timeouts.

This is a side-effect tool — by default it WILL kill processes and write
summary.json. Use --dry-run to scan only.

Usage:
    python tools/shard_watchdog.py <shards_dir> [--threshold-min 5] [--dry-run]
"""
from __future__ import annotations
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

# tools/recover_stuck_shard.py is in the same directory
sys.path.insert(0, str(Path(__file__).parent))
from recover_stuck_shard import build_summary


def find_stuck_shards(shards_dir: Path, threshold_seconds: float) -> list[tuple[Path, int, float]]:
    """Return (shard_dir, row_count, age_seconds) for shards that look stuck."""
    stuck = []
    now = time.time()
    for entry in sorted(shards_dir.iterdir()):
        if not entry.is_dir() or not entry.name.startswith("shard-"):
            continue
        games = entry / "games.jsonl"
        summary = entry / "summary.json"
        if not games.exists() or summary.exists():
            continue
        try:
            mtime = games.stat().st_mtime
            age = now - mtime
        except OSError:
            continue
        if age < threshold_seconds:
            continue
        # count rows
        try:
            with games.open("r", encoding="utf-8") as f:
                n = sum(1 for _ in f)
        except OSError:
            continue
        stuck.append((entry, n, age))
    return stuck


def find_worker_pids(shard_dir: Path) -> list[int]:
    """Find python.exe PIDs whose command line references this shard.
    Matches the shard's basename (e.g. shard-00078) anywhere in the cmdline,
    since the worker process holds a relative path like
    `...shards\shard-00078`, not the absolute path the watchdog is given.
    """
    shard_name = shard_dir.name
    cmd = (
        "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | "
        f"Where-Object {{ $_.CommandLine -like '*{shard_name}*' }} | "
        "Select-Object -ExpandProperty ProcessId"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", cmd],
        capture_output=True, text=True, timeout=30,
    )
    pids = []
    for line in out.stdout.splitlines():
        line = line.strip()
        if line.isdigit():
            pids.append(int(line))
    return pids


def soft_kill(pid: int, wait_seconds: float = 10.0) -> bool:
    """Try to stop a process gracefully. Returns True if it exited."""
    try:
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"Stop-Process -Id {pid} -ErrorAction SilentlyContinue"],
            capture_output=True, timeout=10,
        )
    except Exception:
        pass
    # Wait for exit
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        check = subprocess.run(
            ["powershell", "-NoProfile", "-Command", f"Get-Process -Id {pid} -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id"],
            capture_output=True, text=True, timeout=10,
        )
        if not check.stdout.strip():
            return True
        time.sleep(0.5)
    return False


def force_kill(pid: int) -> None:
    subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"Stop-Process -Id {pid} -Force -ErrorAction SilentlyContinue"],
        capture_output=True, timeout=10,
    )


def recover_shard(shard_dir: Path, expected_games: int = 1000) -> dict:
    """Write a synthetic finished summary.json for a stuck shard."""
    games = shard_dir / "games.jsonl"
    if not games.exists():
        raise FileNotFoundError(f"no games.jsonl in {shard_dir}")
    with games.open("r", encoding="utf-8") as f:
        n = sum(1 for _ in f)
    missing = expected_games - n
    if missing < 0:
        missing = 0
    summary, _ = build_summary(shard_dir, missing)
    out = shard_dir / "summary.json"
    out.write_text(json.dumps(summary, indent=2, sort_keys=True), encoding="utf-8")
    return {"shard": shard_dir.name, "rows": n, "missing_treated_as_timeout": missing,
            "totals": summary["totals"]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("shards_dir", type=Path)
    ap.add_argument("--threshold-min", type=float, default=5.0,
                    help="A shard is stuck if its games.jsonl mtime is older than this many minutes (default 5)")
    ap.add_argument("--expected-games", type=int, default=1000)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--kill-workers", action="store_true", default=True,
                    help="Kill worker processes for stuck shards (default: True)")
    ap.add_argument("--no-kill-workers", dest="kill_workers", action="store_false")
    args = ap.parse_args()

    threshold_seconds = args.threshold_min * 60
    stuck = find_stuck_shards(args.shards_dir, threshold_seconds)
    if not stuck:
        print(f"[{time.strftime('%H:%M:%S')}] no stuck shards (threshold {args.threshold_min} min)")
        return 0

    print(f"[{time.strftime('%H:%M:%S')}] found {len(stuck)} stuck shard(s):")
    for sd, n, age in stuck:
        print(f"  {sd.name}  rows={n}  age={age/60:.1f} min")

    if args.dry_run:
        print("DRY RUN: not killing workers or writing summaries")
        return 0

    results = []
    for sd, n, age in stuck:
        print(f"\n--- recovering {sd.name} ---")
        if args.kill_workers:
            pids = find_worker_pids(sd)
            print(f"  worker PIDs: {pids}")
            for pid in pids:
                if soft_kill(pid):
                    print(f"  soft-killed {pid}")
                else:
                    print(f"  soft-kill timed out, force-killing {pid}")
                    force_kill(pid)
            # extra grace period
            time.sleep(2)
            still_alive = find_worker_pids(sd)
            for pid in still_alive:
                force_kill(pid)
                print(f"  force-killed residual {pid}")
        info = recover_shard(sd, args.expected_games)
        info["age_min"] = age / 60
        results.append(info)
        print(f"  wrote synthetic summary: {info['totals']}")

    # Summary
    out_log = args.shards_dir.parent / "watchdog_actions.jsonl"
    with out_log.open("a", encoding="utf-8") as f:
        for r in results:
            r["timestamp"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
            f.write(json.dumps(r) + "\n")
    print(f"\nlogged {len(results)} action(s) to {out_log}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
