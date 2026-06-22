"""
Windows Event-Viewer watcher for HSBRSIM benchmark crashes.

Pulls recent Application + System events that match HSBRSIM process crashes
(.NET runtime, application error, application hang) and reports them with
timestamps aligned to our supervisor's last-log timestamp, so we can see
*why* the supervisor + PowerShell scripts died in unison.

Modes:
  --lookback-hours 24   (default): how far back to query
  --since-state PATH    (default: <shards_dir>/../watch_state.json):
                         stores the highest RecordId seen, so repeated
                         runs only report new events.
  --dry-run             print what would be reported, no state update

The script does NOT touch the supervisor or any HSBRSIM process.
"""
from __future__ import annotations
import argparse
import json
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RUN_DIR = REPO_ROOT / "benchmark_runs" / "strategy-200k-trained-noanomaly"

# Event-IDs we care about, grouped by category
APP_CRASH_IDS = {
    1000,  # Application Error
    1001,  # .NET Runtime Error (often logged alongside 1000)
    1002,  # Application Hang
    1026,  # .NET Runtime (CLR)
}
SVC_CRASH_IDS = {
    7034,  # Service crashed unexpectedly
    7035,  # Service sent a Start/Stop control
    7045,  # Service installed
}
OOM_IDS = {2004}  # Resource Exhaustion (Windows resource exhaustion detector)


def run_powershell(ps_cmd: str) -> str:
    """Run a PowerShell command and return its stdout (UTF-8)."""
    out = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps_cmd],
        capture_output=True, text=True, timeout=60,
    )
    if out.returncode != 0 and not out.stdout.strip():
        return ""
    return out.stdout


def fetch_events(lookback_hours: float) -> list[dict]:
    """Return a list of dicts: TimeCreated, ProviderName, Id, LevelDisplayName, Message."""
    # Convert lookback to a start time filter for Get-WinEvent
    ps = (
        f"$start = (Get-Date).AddHours(-{lookback_hours}); "
        f"$ids = @({','.join(str(i) for i in (APP_CRASH_IDS | SVC_CRASH_IDS | OOM_IDS))}); "
        # Get-WinEvent with FilterHashtable requires either -LogName or -Path; using -LogName for Application + System
        "$ev = @(); "
        "foreach ($log in 'Application', 'System') { "
        "  try { "
        "    $ev += Get-WinEvent -FilterHashtable @{LogName=$log; Id=$ids; StartTime=$start} -ErrorAction Stop "
        "  } catch { } "
        "}; "
        "$ev | Sort-Object TimeCreated | "
        "Select-Object TimeCreated, ProviderName, Id, LevelDisplayName, Message, RecordId | "
        "ConvertTo-Json -Depth 4"
    )
    raw = run_powershell(ps)
    if not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        print(f"WARN: failed to parse Get-WinEvent JSON: {exc}", file=sys.stderr)
        return []
    if isinstance(parsed, dict):
        parsed = [parsed]
    return parsed


def filter_relevant(events: list[dict], keywords: list[str]) -> list[dict]:
    """Keep events whose Message mentions any of the keywords (case-insensitive)."""
    out = []
    for e in events:
        msg = (e.get("Message") or "").lower()
        if any(k.lower() in msg for k in keywords):
            out.append(e)
    return out


def load_state(state_path: Path) -> int:
    if not state_path.exists():
        return 0
    try:
        return int(json.loads(state_path.read_text(encoding="utf-8")).get("last_record_id", 0))
    except (OSError, ValueError, KeyError):
        return 0


def save_state(state_path: Path, last_record_id: int) -> None:
    state_path.write_text(
        json.dumps({"last_record_id": last_record_id, "updated_at": datetime.now().isoformat()}),
        encoding="utf-8",
    )


def summarize(events: list[dict]) -> str:
    if not events:
        return "(no relevant events)"
    lines = []
    for e in events:
        ts = e.get("TimeCreated")
        if isinstance(ts, str):
            try:
                dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                ts = dt.strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
        prov = e.get("ProviderName", "?")
        eid = e.get("Id", "?")
        lvl = e.get("LevelDisplayName", "?")
        msg = (e.get("Message") or "").strip().replace("\r", "").replace("\n", " | ")
        # Truncate long messages
        if len(msg) > 400:
            msg = msg[:397] + "..."
        lines.append(f"[{ts}] {prov}/{eid} ({lvl}): {msg}")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--shards-dir", type=Path, default=DEFAULT_RUN_DIR / "shards")
    ap.add_argument(
        "--supervisor-log",
        type=Path,
        default=None,
        help="Optional supervisor log to align crash events against.",
    )
    ap.add_argument("--state", type=Path, default=None,
                    help="Path to a state file that records the last seen RecordId (default: <shards_dir>/../event_watcher_state.json)")
    ap.add_argument("--lookback-hours", type=float, default=24.0)
    ap.add_argument("--keywords", type=str, default="python.exe,pwsh.exe,run_benchmark,strategy-200k",
                    help="Comma-separated substrings to match against event Message")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--reset-state", action="store_true", help="Wipe state file before run")
    args = ap.parse_args()

    state_path = args.state or (args.shards_dir.parent / "event_watcher_state.json")
    if args.reset_state and state_path.exists():
        state_path.unlink()

    last_record_id = load_state(state_path)
    keywords = [k.strip() for k in args.keywords.split(",") if k.strip()]
    print(f"[event_watcher] looking back {args.lookback_hours}h; keywords={keywords}; last_record_id={last_record_id}")
    events = fetch_events(args.lookback_hours)
    print(f"[event_watcher] fetched {len(events)} events")
    relevant = filter_relevant(events, keywords)
    # Only report events newer than the last_record_id we've seen
    new_events = []
    max_record_id = last_record_id
    for e in relevant:
        rec_id = e.get("RecordId", 0)
        if rec_id is None:
            rec_id = 0
        if rec_id > max_record_id:
            new_events.append(e)
            max_record_id = max(max_record_id, rec_id)

    print(f"[event_watcher] {len(new_events)} new relevant events (max RecordId={max_record_id})")
    print(summarize(new_events))

    # Cross-reference with supervisor log: when did the supervisor last log?
    if args.supervisor_log is not None and args.supervisor_log.exists():
        try:
            mtime = args.supervisor_log.stat().st_mtime
            last_log_str = datetime.fromtimestamp(mtime).astimezone().strftime("%Y-%m-%d %H:%M:%S")
            print(f"\n[event_watcher] supervisor last log: {last_log_str}")
            # Find events within 5 minutes of supervisor's last log
            nearby = []
            for e in new_events:
                ts = e.get("TimeCreated")
                if isinstance(ts, str):
                    try:
                        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                        dt = dt.astimezone().replace(tzinfo=None)
                        delta_min = abs((dt.timestamp() - mtime) / 60)
                        if delta_min <= 5:
                            e = dict(e)
                            e["_delta_min"] = round(delta_min, 1)
                            nearby.append(e)
                    except ValueError:
                        pass
            if nearby:
                print(f"\n[event_watcher] {len(nearby)} event(s) within 5 min of supervisor death:")
                print(summarize(nearby))
            else:
                print("[event_watcher] no events within 5 min of supervisor death")
        except OSError:
            pass

    if not args.dry_run:
        save_state(state_path, max_record_id)
        print(f"\n[event_watcher] saved state to {state_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
