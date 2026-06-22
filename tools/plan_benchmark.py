from __future__ import annotations

import argparse
import html
import json
import math
import os
import time
from pathlib import Path
from typing import Any

from run_benchmark import DEFAULT_HERO_IDS, inactive_benchmark_ids, is_real_benchmark_card_id, load_hero_pool


FAST_META_RATE = 28.59
FULL_DECISION_RATE = 15.31
DEFAULT_TARGET_HOURS = 48.0


def positive_int(value: str) -> int:
    parsed = int(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be greater than zero")
    return parsed


def ps_quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def compact_number(value: int | float) -> str:
    if isinstance(value, float) and not value.is_integer():
        return f"{value:,.2f}"
    return f"{int(value):,}"


def format_duration(seconds: float) -> str:
    if seconds <= 0:
        return "n/a"
    minutes, sec = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    days, hours = divmod(hours, 24)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    parts.append(f"{sec}s")
    return " ".join(parts)


def measured_rate_for_args(args: argparse.Namespace) -> float:
    return FAST_META_RATE if args.no_decisions else FULL_DECISION_RATE


def required_rate(games: int, target_hours: float) -> float:
    return games / (target_hours * 3600)


def default_machine_count(args: argparse.Namespace) -> int:
    machine_rate = args.machine_rate or measured_rate_for_args(args)
    if args.machines:
        return args.machines
    return max(1, math.ceil(required_rate(args.games, args.target_hours) / machine_rate))


def machine_assignments_for_shards(shards: list[dict[str, Any]], machine_count: int) -> list[dict[str, Any]]:
    planned_shards = len(shards)
    per_machine = math.ceil(planned_shards / machine_count) if machine_count > 0 else planned_shards
    assignments = []
    for index in range(machine_count):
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
                "shards": len(rows),
            }
        )
    return assignments


def shard_id(index: int) -> str:
    return f"shard-{index:05d}"


def build_shards(args: argparse.Namespace) -> list[dict[str, Any]]:
    shard_count = math.ceil(args.games / args.shard_size)
    shards = []
    for index in range(shard_count):
        seed_start = args.seed_start + index * args.shard_size
        games = min(args.shard_size, args.games - index * args.shard_size)
        sid = shard_id(index + 1)
        out_dir = args.out_dir / "shards" / sid
        shards.append(
            {
                "id": sid,
                "index": index + 1,
                "games": games,
                "seed_start": seed_start,
                "seed_end_exclusive": seed_start + games,
                "out_dir": str(out_dir),
            }
        )
    return shards


def benchmark_args_for_shard(args: argparse.Namespace, shard: dict[str, Any]) -> list[str]:
    command = [
        "tools\\run_benchmark.py",
        "--games",
        str(shard["games"]),
        "--seed-start",
        str(shard["seed_start"]),
        "--workers",
        str(args.workers),
        "--out-dir",
        shard["out_dir"],
        "--max-turns",
        str(args.max_turns),
        "--game-timeout-seconds",
        str(args.game_timeout_seconds),
        "--slow-limit",
        str(args.slow_limit),
        "--progress-every",
        str(args.progress_every),
        "--hero-selection",
        args.hero_selection,
        "--policy",
        args.policy,
    ]
    if args.policy_weights is not None:
        command.extend(["--policy-weights", str(args.policy_weights)])
    if args.hero_selection == "fixed":
        command.append("--hero-ids")
        command.extend(args.hero_ids)
    if args.hero_pool_file is not None:
        command.extend(["--hero-pool-file", str(args.hero_pool_file)])
    if args.real_only:
        command.append("--real-only")
    if args.no_anomaly:
        command.append("--no-anomaly")
    if args.include_board_cards:
        command.append("--include-board-cards")
    if args.no_decisions:
        command.append("--no-decisions")
    if args.keep_jsonl:
        command.append("--keep-jsonl")
    if args.resume:
        command.append("--resume")
    return command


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


def build_manifest(args: argparse.Namespace, shards: list[dict[str, Any]]) -> dict[str, Any]:
    shard_rows = []
    for shard in shards:
        command = benchmark_args_for_shard(args, shard)
        status = read_shard_status(shard)
        shard_rows.append({**shard, "command": command, "status": status})

    completed_games = sum(
        row["status"]["succeeded"]
        for row in shard_rows
        if row["status"]["state"] == "complete"
    )
    succeeded_games = sum(row["status"]["succeeded"] for row in shard_rows)
    issue_count = sum(
        row["status"]["failed"] + row["status"]["timed_out"] + row["status"]["worker_crashes"]
        for row in shard_rows
    )
    observed_wall_seconds = sum(
        row["status"]["wall_seconds"]
        for row in shard_rows
        if row["status"]["succeeded"] > 0 and row["status"]["wall_seconds"] > 0
    )
    observed_rate = succeeded_games / observed_wall_seconds if observed_wall_seconds > 0 else 0.0
    remaining_games = max(0, args.games - succeeded_games)
    estimated_total_seconds = args.games / observed_rate if observed_rate > 0 else 0.0
    estimated_remaining_seconds = remaining_games / observed_rate if observed_rate > 0 else 0.0
    machine_rate = args.machine_rate or measured_rate_for_args(args)
    machine_count = default_machine_count(args)
    capacity_rate = machine_count * machine_rate

    return {
        "created_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "repo_root": str(Path.cwd()),
        "python": str(args.python),
        "config": {
            "games": args.games,
            "seed_start": args.seed_start,
            "seed_end_exclusive": args.seed_start + args.games,
            "shard_size": args.shard_size,
            "shards": len(shard_rows),
            "workers_per_shard": args.workers,
            "max_turns": args.max_turns,
            "game_timeout_seconds": args.game_timeout_seconds,
            "slow_limit": args.slow_limit,
            "progress_every": args.progress_every,
            "hero_selection": args.hero_selection,
            "policy": args.policy,
            "policy_weights_file": str(args.policy_weights) if args.policy_weights else None,
            "hero_ids": args.hero_ids if args.hero_selection == "fixed" else [],
            "hero_pool_size": len(getattr(args, "hero_pool", [])),
            "hero_pool_source_size": int(getattr(args, "hero_pool_source_size", 0) or len(getattr(args, "hero_pool", []))),
            "real_only": bool(args.real_only),
            "excluded_hero_pool_size": len(getattr(args, "excluded_hero_pool_ids", [])),
            "excluded_hero_pool_ids": list(getattr(args, "excluded_hero_pool_ids", [])),
            "hero_pool_file": str(args.hero_pool_file) if args.hero_pool_file else None,
            "apply_anomaly": not args.no_anomaly,
            "include_board_cards": args.include_board_cards,
            "record_decisions": not args.no_decisions,
            "keep_jsonl": args.keep_jsonl,
            "resume": args.resume,
        },
        "execution": {
            "target_hours": args.target_hours,
            "required_games_per_second": required_rate(args.games, args.target_hours),
            "machine_rate": machine_rate,
            "machines": machine_count,
            "capacity_games_per_second": capacity_rate,
            "estimated_wall_seconds": args.games / capacity_rate if capacity_rate > 0 else 0.0,
            "rate_source": "override" if args.machine_rate else ("fast_meta_baseline" if args.no_decisions else "full_decision_baseline"),
            "assignments": machine_assignments_for_shards(shard_rows, machine_count),
        },
        "totals": {
            "planned_games": args.games,
            "planned_shards": len(shard_rows),
            "complete_shards": sum(1 for row in shard_rows if row["status"]["state"] == "complete"),
            "pending_shards": sum(1 for row in shard_rows if row["status"]["state"] == "pending"),
            "review_shards": sum(1 for row in shard_rows if row["status"]["state"] == "needs_review"),
            "completed_games": completed_games,
            "succeeded_games": succeeded_games,
            "issue_count": issue_count,
            "observed_wall_seconds": observed_wall_seconds,
            "observed_games_per_second": observed_rate,
            "remaining_games": remaining_games,
            "estimated_total_wall_seconds": estimated_total_seconds,
            "estimated_remaining_wall_seconds": estimated_remaining_seconds,
        },
        "paths": {
            "out_dir": str(args.out_dir),
            "shards_dir": str(args.out_dir / "shards"),
            "merged_dir": str(args.out_dir / "merged"),
            "manifest": str(args.out_dir / "manifest.json"),
            "setup_worker_script": str(args.out_dir / "setup_worker.ps1"),
            "preflight_machine_script": str(args.out_dir / "preflight_machine.ps1"),
            "run_script": str(args.out_dir / "run_all.ps1"),
            "run_machine_script": str(args.out_dir / "run_machine.ps1"),
            "package_machine_script": str(args.out_dir / "package_machine.ps1"),
            "import_machine_script": str(args.out_dir / "import_machine.ps1"),
            "watch_status_script": str(args.out_dir / "watch_status.ps1"),
            "merge_script": str(args.out_dir / "merge.ps1"),
            "machine_commands": str(args.out_dir / "machine-commands.md"),
            "handoff_dir": str(args.out_dir / "handoff"),
            "html": str(args.out_dir / "index.html"),
            "status_json": str(args.out_dir / "status.json"),
            "status_csv": str(args.out_dir / "machine-assignments.csv"),
        },
        "shards": shard_rows,
    }


def render_powershell_run_script(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    lines = [
        "param(",
        "    [int]$StartShard = 1,",
        "    [int]$EndShard = 0,",
        "    [switch]$Force,",
        f"    [int]$Machines = {int(execution.get('machines', 5))},",
        f"    [double]$TargetHours = {float(execution.get('target_hours', DEFAULT_TARGET_HOURS)):.2f},",
        f"    [double]$MachineRate = {float(execution.get('machine_rate', 0.0)):.2f},",
        "    [string]$AppDir = ''",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$Python = {ps_quote(manifest['python'])}",
        "if (-not (Test-Path -LiteralPath $Python)) { throw \"Python path not found: $Python\" }",
        "$env:PYTHONHASHSEED = '0'",
        "$env:PYTHONUTF8 = '1'",
        "$Shards = @(",
    ]
    for shard in manifest["shards"]:
        args_items = ", ".join(ps_quote(item) for item in shard["command"])
        lines.extend(
            [
                "    @{",
                f"        Id = {shard['index']}",
                f"        Name = {ps_quote(shard['id'])}",
                f"        OutDir = {ps_quote(shard['out_dir'])}",
                f"        Args = @({args_items})",
                "    }",
            ]
        )
    lines.extend(
        [
            ")",
            "foreach ($Shard in $Shards) {",
            "    if ($Shard.Id -lt $StartShard) { continue }",
            "    if ($EndShard -gt 0 -and $Shard.Id -gt $EndShard) { continue }",
            "    $SummaryPath = Join-Path $Shard.OutDir 'summary.json'",
            "    if (-not $Force -and (Test-Path -LiteralPath $SummaryPath)) {",
            "        try {",
            "            $Summary = Get-Content -LiteralPath $SummaryPath -Raw | ConvertFrom-Json",
            "            $Expected = [int]$Summary.totals.expected_games",
            "            $Finished = [int]$Summary.totals.finished",
            "            if ($Finished -eq $Expected) {",
            "                Write-Host \"Skipping finished shard $($Shard.Name)\"",
            "                continue",
            "            }",
            "        } catch {",
            "            Write-Host \"Existing summary could not be read for $($Shard.Name); rerunning.\"",
            "        }",
            "    }",
            "    Write-Host \"Running shard $($Shard.Id): $($Shard.Name)\"",
            "    & $Python @($Shard.Args)",
            "    if ($LASTEXITCODE -ne 0) {",
            "        if (Test-Path -LiteralPath $SummaryPath) {",
            "            $Summary = Get-Content -LiteralPath $SummaryPath -Raw | ConvertFrom-Json",
            "            $Expected = [int]$Summary.totals.expected_games",
            "            $Finished = [int]$Summary.totals.finished",
            "            if ($Finished -eq $Expected) {",
            "                Write-Warning \"Shard $($Shard.Name) exited $LASTEXITCODE but wrote a finished summary; continuing.\"",
            "                continue",
            "            }",
            "        }",
            "        throw \"Shard $($Shard.Name) failed with exit code $LASTEXITCODE\"",
            "    }",
            "}",
            (
                "$StatusArgs = @('tools\\benchmark_status.py', "
                f"{ps_quote(manifest['paths']['manifest'])}, "
                "'--machines', [string]$Machines, "
                "'--target-hours', [string]$TargetHours, "
                "'--out-json', "
                f"{ps_quote(manifest['paths']['status_json'])}, "
                "'--out-csv', "
                f"{ps_quote(manifest['paths']['status_csv'])})"
            ),
            "$StatusArgs += @('--machine-rate', [string]$MachineRate)",
            "& $Python @StatusArgs",
            "if ($LASTEXITCODE -ne 0) { throw \"Status refresh failed with exit code $LASTEXITCODE\" }",
            "if ($AppDir -ne '') {",
            (
                "    $ExportArgs = @('tools\\export_app_artifacts.py', "
                f"{ps_quote(manifest['paths']['manifest'])}, "
                "'--app-dir', $AppDir, '--allow-missing-summary')"
            ),
            "    & $Python @ExportArgs",
            "    if ($LASTEXITCODE -ne 0) { throw \"App artifact export failed with exit code $LASTEXITCODE\" }",
            "}",
            f"Write-Host \"All selected shards finished. Run {manifest['paths']['merge_script']} to merge summaries.\"",
            "",
        ]
    )
    return "\n".join(lines)


def render_powershell_setup_script(manifest: dict[str, Any]) -> str:
    lines = [
        "param(",
        "    [int]$Machine = 0,",
        "    [string]$BootstrapPython = '',",
        "    [switch]$SkipInstall,",
        "    [switch]$NoPreflight,",
        "    [switch]$NoCreateDirs,",
        "    [double]$MinFreeGB = 5",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$VenvPython = {ps_quote(manifest['python'])}",
        "$env:PYTHONHASHSEED = '0'",
        "$env:PYTHONUTF8 = '1'",
        "$VenvScripts = Split-Path -Parent $VenvPython",
        "$VenvDir = Split-Path -Parent $VenvScripts",
        "",
        "function Invoke-BootstrapPython {",
        "    param([string[]]$Arguments)",
        "    if ($BootstrapPython) {",
        "        & $BootstrapPython @Arguments",
        "        if ($LASTEXITCODE -eq 0) { return }",
        "        throw \"Bootstrap Python failed with exit code ${LASTEXITCODE}: $BootstrapPython\"",
        "    }",
        "    $Candidates = @(",
        "        @{ Exe = 'py'; Args = @('-3') },",
        "        @{ Exe = 'python'; Args = @() }",
        "    )",
        "    foreach ($Candidate in $Candidates) {",
        "        try {",
        "            & $Candidate.Exe @($Candidate.Args + $Arguments)",
        "            if ($LASTEXITCODE -eq 0) { return }",
        "        } catch {",
        "            continue",
        "        }",
        "    }",
        "    throw \"Could not run a Python launcher. Install Python 3.10+ or pass -BootstrapPython.\"",
        "}",
        "",
        "if (-not (Test-Path -LiteralPath $VenvPython)) {",
        "    Write-Host \"Creating virtual environment at $VenvDir\"",
        "    Invoke-BootstrapPython @('-m', 'venv', $VenvDir)",
        "}",
        "if (-not (Test-Path -LiteralPath $VenvPython)) { throw \"Virtual environment Python was not created: $VenvPython\" }",
        "$Version = & $VenvPython --version",
        "if ($LASTEXITCODE -ne 0) { throw \"Virtual environment Python failed with exit code $LASTEXITCODE\" }",
        "Write-Host \"Python: $Version\"",
        "",
        "if (-not $SkipInstall) {",
        "    Write-Host \"Installing HSBRSIM benchmark dependencies into $VenvDir\"",
        "    & $VenvPython -m pip install --upgrade pip",
        "    if ($LASTEXITCODE -ne 0) { throw \"pip upgrade failed with exit code $LASTEXITCODE\" }",
        "    & $VenvPython -m pip install -e '.[dev]'",
        "    if ($LASTEXITCODE -ne 0) { throw \"editable install failed with exit code $LASTEXITCODE\" }",
        "} else {",
        "    Write-Host \"Skipping dependency install.\"",
        "}",
        "",
        "$CardDefs = 'hsdata\\CardDefs.xml'",
        "if (-not (Test-Path -LiteralPath $CardDefs)) {",
        "    Write-Host \"Card data missing; trying git submodule update for hsdata.\"",
        "    if (Get-Command git -ErrorAction SilentlyContinue) {",
        "        & git submodule update --init --recursive hsdata",
        "    }",
        "}",
        "if (-not (Test-Path -LiteralPath $CardDefs)) { throw \"Required card data missing: $CardDefs\" }",
        "",
        "& $VenvPython -c \"import pathlib; import hsrl; p = pathlib.Path('hsdata/CardDefs.xml'); assert p.exists(), p; print('Import and card data check passed')\"",
        "if ($LASTEXITCODE -ne 0) { throw \"Python import/card-data check failed with exit code $LASTEXITCODE\" }",
        "",
        "if (-not $NoPreflight -and $Machine -gt 0) {",
        f"    $Preflight = {ps_quote(manifest['paths']['preflight_machine_script'])}",
        "    $PreflightArgs = @{ Machine = $Machine; MinFreeGB = $MinFreeGB }",
        "    if ($NoCreateDirs) { $PreflightArgs.NoCreateDirs = $true }",
        "    & $Preflight @PreflightArgs",
        "    if ($LASTEXITCODE -ne 0) { throw \"preflight failed with exit code $LASTEXITCODE\" }",
        "} elseif ($Machine -le 0) {",
        "    Write-Host \"Setup complete. Run preflight_machine.ps1 with -Machine N before launching a worker.\"",
        "} else {",
        "    Write-Host \"Setup complete. Preflight was skipped.\"",
        "}",
        "",
    ]
    return "\n".join(lines)


def render_powershell_preflight_script(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    assignments = execution.get("assignments", [])
    required_scripts = [
        manifest["paths"]["manifest"],
        manifest["paths"]["setup_worker_script"],
        manifest["paths"]["run_script"],
        manifest["paths"]["run_machine_script"],
        manifest["paths"]["package_machine_script"],
        manifest["paths"]["import_machine_script"],
        manifest["paths"]["watch_status_script"],
        manifest["paths"]["merge_script"],
        "tools\\run_benchmark.py",
        "tools\\benchmark_status.py",
        "tools\\merge_benchmarks.py",
        "tools\\export_app_artifacts.py",
    ]
    lines = [
        "param(",
        "    [int]$Machine = 1,",
        "    [double]$MinFreeGB = 5,",
        "    [switch]$NoCreateDirs",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$Python = {ps_quote(manifest['python'])}",
        "$env:PYTHONHASHSEED = '0'",
        "$env:PYTHONUTF8 = '1'",
        "$Assignments = @(",
    ]
    for row in assignments:
        lines.append(
            "    @{ "
            f"Machine = {int(row['machine'])}; "
            f"StartShard = {int(row['start_shard'])}; "
            f"EndShard = {int(row['end_shard'])}; "
            f"StartId = {ps_quote(row['start_id'])}; "
            f"EndId = {ps_quote(row['end_id'])}; "
            f"PlannedGames = {int(row['planned_games'])} "
            "}"
        )
    lines.extend([" )".strip(), "$Shards = @("])
    for shard in manifest["shards"]:
        lines.append(
            "    @{ "
            f"Id = {int(shard['index'])}; "
            f"Name = {ps_quote(shard['id'])}; "
            f"OutDir = {ps_quote(shard['out_dir'])}; "
            f"Games = {int(shard['games'])}; "
            f"SeedStart = {int(shard['seed_start'])}; "
            f"SeedEndExclusive = {int(shard['seed_end_exclusive'])} "
            "}"
        )
    lines.extend(
        [
            ")",
            "$Assignment = $Assignments | Where-Object { $_.Machine -eq $Machine }",
            "if (-not $Assignment) {",
            "    $Known = ($Assignments | ForEach-Object { $_.Machine }) -join ', '",
            "    throw \"Unknown machine $Machine. Expected one of: $Known\"",
            "}",
            "$SelectedShards = $Shards | Where-Object { $_.Id -ge $Assignment.StartShard -and $_.Id -le $Assignment.EndShard }",
            "if (-not $SelectedShards) { throw \"No shards assigned to machine $Machine\" }",
            "Write-Host \"Preflight for machine ${Machine}: shards $($Assignment.StartShard)-$($Assignment.EndShard) ($($Assignment.StartId)..$($Assignment.EndId)), $($Assignment.PlannedGames) planned games.\"",
            "if (-not (Test-Path -LiteralPath $Python)) { throw \"Python path not found: $Python\" }",
            "$PythonVersion = & $Python --version",
            "if ($LASTEXITCODE -ne 0) { throw \"Python failed to start with exit code $LASTEXITCODE\" }",
            "Write-Host \"Python: $PythonVersion\"",
        ]
    )
    for path in required_scripts:
        lines.append(f"if (-not (Test-Path -LiteralPath {ps_quote(path)})) {{ throw \"Required file missing: {path}\" }}")
    lines.extend(
        [
            "$CardDefs = 'hsdata\\CardDefs.xml'",
            "if (-not (Test-Path -LiteralPath $CardDefs)) { throw \"Required card data missing: $CardDefs\" }",
            "$RootPath = Resolve-Path -LiteralPath .",
            "$DriveName = ([System.IO.Path]::GetPathRoot($RootPath.Path)).TrimEnd('\\').TrimEnd(':')",
            "$Drive = Get-PSDrive -Name $DriveName -ErrorAction Stop",
            "$FreeGB = [math]::Round($Drive.Free / 1GB, 2)",
            "Write-Host \"Free disk on $($Drive.Name): $FreeGB GB\"",
            "if ($FreeGB -lt $MinFreeGB) { throw \"Free disk $FreeGB GB is below required $MinFreeGB GB\" }",
            "$Complete = 0",
            "$Review = 0",
            "$Pending = 0",
            "foreach ($Shard in $SelectedShards) {",
            "    if (-not $NoCreateDirs) { New-Item -ItemType Directory -Force -Path $Shard.OutDir | Out-Null }",
            "    $SummaryPath = Join-Path $Shard.OutDir 'summary.json'",
            "    if (-not (Test-Path -LiteralPath $SummaryPath)) { $Pending += 1; continue }",
            "    try {",
            "        $Summary = Get-Content -LiteralPath $SummaryPath -Raw | ConvertFrom-Json",
            "        $Expected = [int]$Summary.totals.expected_games",
            "        $Succeeded = [int]$Summary.totals.succeeded",
            "        $Issues = [int]$Summary.totals.failed + [int]$Summary.totals.timed_out + [int]$Summary.totals.worker_crashes",
            "        if ($Succeeded -eq $Expected -and $Issues -eq 0) { $Complete += 1 } else { $Review += 1 }",
            "    } catch {",
            "        $Review += 1",
            "    }",
            "}",
            "Write-Host \"Assigned shard status: $Complete complete, $Review review, $Pending pending\"",
            "Write-Host \"Environment: PYTHONHASHSEED=$env:PYTHONHASHSEED PYTHONUTF8=$env:PYTHONUTF8\"",
            "Write-Host \"Preflight passed for machine $Machine.\"",
            "",
        ]
    )
    return "\n".join(lines)


def render_powershell_machine_script(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    assignments = execution.get("assignments", [])
    lines = [
        "param(",
        "    [int]$Machine = 1,",
        "    [switch]$Force,",
        "    [string]$AppDir = ''",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        "$Assignments = @(",
    ]
    for row in assignments:
        lines.append(
            "    @{ "
            f"Machine = {int(row['machine'])}; "
            f"StartShard = {int(row['start_shard'])}; "
            f"EndShard = {int(row['end_shard'])}; "
            f"StartId = {ps_quote(row['start_id'])}; "
            f"EndId = {ps_quote(row['end_id'])}; "
            f"PlannedGames = {int(row['planned_games'])} "
            "}"
        )
    lines.extend(
        [
            ")",
            "$Assignment = $Assignments | Where-Object { $_.Machine -eq $Machine }",
            "if (-not $Assignment) {",
            "    $Known = ($Assignments | ForEach-Object { $_.Machine }) -join ', '",
            "    throw \"Unknown machine $Machine. Expected one of: $Known\"",
            "}",
            f"$RunScript = {ps_quote(manifest['paths']['run_script'])}",
            "if (-not (Test-Path -LiteralPath $RunScript)) { throw \"Run script not found: $RunScript\" }",
            "$RunArgs = @{",
            "    StartShard = [int]$Assignment.StartShard",
            "    EndShard = [int]$Assignment.EndShard",
            "    Machines = [int]$Assignments.Count",
            f"    TargetHours = [double]{float(execution.get('target_hours', DEFAULT_TARGET_HOURS)):.2f}",
            f"    MachineRate = [double]{float(execution.get('machine_rate', 0.0)):.2f}",
            "}",
            "if ($Force) { $RunArgs.Force = $true }",
            "if ($AppDir -ne '') { $RunArgs.AppDir = $AppDir }",
            (
                "Write-Host "
                "\"Machine $Machine running shards $($Assignment.StartShard)-$($Assignment.EndShard) "
                "($($Assignment.StartId)..$($Assignment.EndId)), $($Assignment.PlannedGames) planned games.\""
            ),
            "& $RunScript @RunArgs",
            "if ($LASTEXITCODE -ne 0) { throw \"Machine $Machine run failed with exit code $LASTEXITCODE\" }",
            "",
        ]
    )
    return "\n".join(lines)


def render_powershell_package_script(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    assignments = execution.get("assignments", [])
    lines = [
        "param(",
        "    [int]$Machine = 1,",
        "    [string]$OutDir = '',",
        "    [switch]$AllowIncomplete,",
        "    [switch]$IncludeHtml",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$DefaultOutDir = {ps_quote(manifest['paths']['handoff_dir'])}",
        "if ($OutDir -eq '') { $OutDir = $DefaultOutDir }",
        "New-Item -ItemType Directory -Force -Path $OutDir | Out-Null",
        "$Assignments = @(",
    ]
    for row in assignments:
        lines.append(
            "    @{ "
            f"Machine = {int(row['machine'])}; "
            f"StartShard = {int(row['start_shard'])}; "
            f"EndShard = {int(row['end_shard'])}; "
            f"StartId = {ps_quote(row['start_id'])}; "
            f"EndId = {ps_quote(row['end_id'])}; "
            f"PlannedGames = {int(row['planned_games'])} "
            "}"
        )
    lines.extend([" )".strip(), "$Shards = @("])
    for shard in manifest["shards"]:
        lines.append(
            "    @{ "
            f"Id = {int(shard['index'])}; "
            f"Name = {ps_quote(shard['id'])}; "
            f"OutDir = {ps_quote(shard['out_dir'])}; "
            f"Games = {int(shard['games'])} "
            "}"
        )
    lines.extend(
        [
            ")",
            "$Assignment = $Assignments | Where-Object { $_.Machine -eq $Machine }",
            "if (-not $Assignment) {",
            "    $Known = ($Assignments | ForEach-Object { $_.Machine }) -join ', '",
            "    throw \"Unknown machine $Machine. Expected one of: $Known\"",
            "}",
            "$SelectedShards = $Shards | Where-Object { $_.Id -ge $Assignment.StartShard -and $_.Id -le $Assignment.EndShard }",
            "if (-not $SelectedShards) { throw \"No shards assigned to machine $Machine\" }",
            "$PlanName = Split-Path -Leaf $DefaultOutDir",
            "if ($PlanName -eq 'handoff') { $PlanName = Split-Path -Leaf (Split-Path -Parent $DefaultOutDir) }",
            "$Stage = Join-Path $OutDir (\"stage-machine-{0:00}\" -f $Machine)",
            "if (Test-Path -LiteralPath $Stage) { Remove-Item -LiteralPath $Stage -Recurse -Force }",
            "New-Item -ItemType Directory -Force -Path (Join-Path $Stage 'shards') | Out-Null",
            "$Packaged = @()",
            "foreach ($Shard in $SelectedShards) {",
            "    $SummaryPath = Join-Path $Shard.OutDir 'summary.json'",
            "    if (-not (Test-Path -LiteralPath $SummaryPath)) {",
            "        if ($AllowIncomplete) { Write-Host \"Skipping missing summary for $($Shard.Name)\"; continue }",
            "        throw \"Missing summary for $($Shard.Name): $SummaryPath\"",
            "    }",
            "    $Summary = Get-Content -LiteralPath $SummaryPath -Raw | ConvertFrom-Json",
            "    $Expected = [int]$Summary.totals.expected_games",
            "    $Succeeded = [int]$Summary.totals.succeeded",
            "    $Issues = [int]$Summary.totals.failed + [int]$Summary.totals.timed_out + [int]$Summary.totals.worker_crashes",
            "    if (-not $AllowIncomplete -and ($Succeeded -ne $Expected -or $Issues -ne 0)) {",
            "        throw \"Shard $($Shard.Name) is not clean: succeeded=$Succeeded expected=$Expected issues=$Issues\"",
            "    }",
            "    $ShardStage = Join-Path (Join-Path $Stage 'shards') $Shard.Name",
            "    New-Item -ItemType Directory -Force -Path $ShardStage | Out-Null",
            "    Copy-Item -LiteralPath $SummaryPath -Destination (Join-Path $ShardStage 'summary.json') -Force",
            "    $HtmlPath = Join-Path $Shard.OutDir 'index.html'",
            "    if ($IncludeHtml -and (Test-Path -LiteralPath $HtmlPath)) {",
            "        Copy-Item -LiteralPath $HtmlPath -Destination (Join-Path $ShardStage 'index.html') -Force",
            "    }",
            "    $Packaged += @{ shard = $Shard.Name; index = $Shard.Id; games = $Shard.Games; summary = \"shards/$($Shard.Name)/summary.json\" }",
            "}",
            "if (-not $Packaged -and -not $AllowIncomplete) { throw \"No shard summaries were packaged\" }",
            "$ManifestPath = " + ps_quote(manifest["paths"]["manifest"]),
            "if (Test-Path -LiteralPath $ManifestPath) { Copy-Item -LiteralPath $ManifestPath -Destination (Join-Path $Stage 'manifest.json') -Force }",
            "$StatusPath = " + ps_quote(manifest["paths"]["status_json"]),
            "if (Test-Path -LiteralPath $StatusPath) { Copy-Item -LiteralPath $StatusPath -Destination (Join-Path $Stage 'status.json') -Force }",
            "$Handoff = @{",
            "    plan = " + ps_quote(manifest["paths"]["manifest"]),
            "    machine = $Machine",
            "    start_shard = $Assignment.StartShard",
            "    end_shard = $Assignment.EndShard",
            "    start_id = $Assignment.StartId",
            "    end_id = $Assignment.EndId",
            "    generated_at = (Get-Date).ToString('o')",
            "    allow_incomplete = [bool]$AllowIncomplete",
            "    packaged_shards = $Packaged",
            "}",
            "$Handoff | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath (Join-Path $Stage 'machine-handoff.json') -Encoding utf8",
            "$ArchivePath = Join-Path $OutDir (\"{0}-machine-{1:00}.zip\" -f $PlanName, $Machine)",
            "if (Test-Path -LiteralPath $ArchivePath) { Remove-Item -LiteralPath $ArchivePath -Force }",
            "$StageItems = Join-Path $Stage '*'",
            "Compress-Archive -Path $StageItems -DestinationPath $ArchivePath -Force",
            "Remove-Item -LiteralPath $Stage -Recurse -Force",
            "Write-Host \"Packaged $($Packaged.Count) shard summary file(s) to $ArchivePath\"",
            "",
        ]
    )
    return "\n".join(lines)


def render_powershell_import_script(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    lines = [
        "param(",
        "    [Parameter(Mandatory=$true)]",
        "    [string[]]$ArchivePath,",
        "    [switch]$Force",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$ShardsDir = {ps_quote(manifest['paths']['shards_dir'])}",
        f"$Python = {ps_quote(manifest['python'])}",
        "$TempRoot = Join-Path ([System.IO.Path]::GetTempPath()) (\"hsbrsim-import-{0}\" -f ([System.Guid]::NewGuid().ToString('N')))",
        "New-Item -ItemType Directory -Force -Path $TempRoot | Out-Null",
        "$Imported = 0",
        "try {",
        "    foreach ($Archive in $ArchivePath) {",
        "        $ResolvedArchives = Resolve-Path -Path $Archive",
        "        foreach ($Resolved in $ResolvedArchives) {",
        "        $Stage = Join-Path $TempRoot ([System.IO.Path]::GetFileNameWithoutExtension($Resolved.Path))",
        "        Expand-Archive -LiteralPath $Resolved.Path -DestinationPath $Stage -Force",
        "        $IncomingShardsDir = Join-Path $Stage 'shards'",
        "        if (-not (Test-Path -LiteralPath $IncomingShardsDir)) { throw \"Archive does not contain a shards directory: $Archive\" }",
        "        Get-ChildItem -LiteralPath $IncomingShardsDir -Directory | ForEach-Object {",
        "            $SourceSummary = Join-Path $_.FullName 'summary.json'",
        "            if (-not (Test-Path -LiteralPath $SourceSummary)) { throw \"Missing summary.json in $($_.FullName)\" }",
        "            $DestDir = Join-Path $ShardsDir $_.Name",
        "            $DestSummary = Join-Path $DestDir 'summary.json'",
        "            New-Item -ItemType Directory -Force -Path $DestDir | Out-Null",
        "            if ((Test-Path -LiteralPath $DestSummary) -and -not $Force) {",
        "                $ExistingHash = (Get-FileHash -LiteralPath $DestSummary -Algorithm SHA256).Hash",
        "                $SourceHash = (Get-FileHash -LiteralPath $SourceSummary -Algorithm SHA256).Hash",
        "                if ($ExistingHash -ne $SourceHash) { throw \"Refusing to overwrite different summary: $DestSummary. Use -Force to replace it.\" }",
        "                Write-Host \"Skipping already imported $($_.Name)\"",
        "            } else {",
        "                Copy-Item -LiteralPath $SourceSummary -Destination $DestSummary -Force",
        "                Write-Host \"Imported $($_.Name)\"",
        "                $script:Imported += 1",
        "            }",
        "        }",
        "        }",
        "    }",
        "} finally {",
        "    if (Test-Path -LiteralPath $TempRoot) { Remove-Item -LiteralPath $TempRoot -Recurse -Force }",
        "}",
        (
            "$StatusArgs = @('tools\\benchmark_status.py', "
            f"{ps_quote(manifest['paths']['manifest'])}, "
            f"'--machines', {ps_quote(str(int(execution.get('machines', 5))))}, "
            f"'--target-hours', {ps_quote(f'{float(execution.get('target_hours', DEFAULT_TARGET_HOURS)):.2f}')}, "
            f"'--machine-rate', {ps_quote(f'{float(execution.get('machine_rate', 0.0)):.2f}')}, "
            f"'--out-json', {ps_quote(manifest['paths']['status_json'])}, "
            f"'--out-csv', {ps_quote(manifest['paths']['status_csv'])})"
        ),
        "& $Python @StatusArgs",
        "if ($LASTEXITCODE -ne 0) { throw \"Status refresh failed with exit code $LASTEXITCODE\" }",
        "Write-Host \"Imported $Imported new shard summary file(s).\"",
        "",
    ]
    return "\n".join(lines)


def render_powershell_watch_status_script(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    lines = [
        "param(",
        "    [int]$IntervalSeconds = 60,",
        "    [int]$Iterations = 0,",
        "    [string]$AppDir = '',",
        "    [switch]$UntilMergeReady",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$Python = {ps_quote(manifest['python'])}",
        f"$ManifestPath = {ps_quote(manifest['paths']['manifest'])}",
        f"$StatusJson = {ps_quote(manifest['paths']['status_json'])}",
        f"$StatusCsv = {ps_quote(manifest['paths']['status_csv'])}",
        "if ($IntervalSeconds -lt 0) { throw '-IntervalSeconds must be zero or greater' }",
        "if ($Iterations -lt 0) { throw '-Iterations must be zero or greater' }",
        "if (-not (Test-Path -LiteralPath $Python)) { throw \"Python path not found: $Python\" }",
        "$env:PYTHONHASHSEED = '0'",
        "$env:PYTHONUTF8 = '1'",
        "$Count = 0",
        "while ($true) {",
        "    $Count += 1",
        "    Write-Host (\"--- status refresh {0} at {1} ---\" -f $Count, (Get-Date).ToString('o'))",
        (
            "    $StatusArgs = @('tools\\benchmark_status.py', $ManifestPath, "
            f"'--machines', {ps_quote(str(int(execution.get('machines', 5))))}, "
            f"'--target-hours', {ps_quote(f'{float(execution.get('target_hours', DEFAULT_TARGET_HOURS)):.2f}')}, "
            f"'--machine-rate', {ps_quote(f'{float(execution.get('machine_rate', 0.0)):.2f}')}, "
            "'--out-json', $StatusJson, '--out-csv', $StatusCsv)"
        ),
        "    & $Python @StatusArgs",
        "    if ($LASTEXITCODE -ne 0) { throw \"Status refresh failed with exit code $LASTEXITCODE\" }",
        "    if ($AppDir -ne '') {",
        "        $ExportArgs = @('tools\\export_app_artifacts.py', $ManifestPath, '--app-dir', $AppDir, '--allow-missing-summary', '--status', $StatusJson)",
        "        & $Python @ExportArgs",
        "        if ($LASTEXITCODE -ne 0) { throw \"App status export failed with exit code $LASTEXITCODE\" }",
        "    }",
        "    $Status = Get-Content -LiteralPath $StatusJson -Raw | ConvertFrom-Json",
        "    $Summary = $Status.summary",
        "    Write-Host (\"Progress: {0}/{1} shards, {2}/{3} games, {4} review, {5} pending\" -f $Summary.complete_shards, $Summary.planned_shards, $Summary.succeeded_games, $Summary.planned_games, $Summary.review_shards, $Summary.pending_shards)",
        "    Write-Host (\"ETA seconds: {0}; merge ready: {1}\" -f $Summary.estimated_remaining_wall_seconds, $Summary.merge_ready)",
        "    if ($UntilMergeReady -and $Summary.merge_ready) {",
        "        Write-Host 'Merge ready; stopping status watch.'",
        "        break",
        "    }",
        "    if ($Iterations -gt 0 -and $Count -ge $Iterations) { break }",
        "    if ($IntervalSeconds -gt 0) { Start-Sleep -Seconds $IntervalSeconds }",
        "}",
        "",
    ]
    return "\n".join(lines)


def render_machine_commands(manifest: dict[str, Any]) -> str:
    execution = manifest.get("execution", {})
    assignments = execution.get("assignments", [])
    mode = "fast hero/composition" if manifest.get("config", {}).get("record_decisions") is False else "decision capture"
    lines = [
        "# HSBRSIM Distributed Machine Commands",
        "",
        f"Plan: `{manifest['paths']['manifest']}`",
        f"Mode: `{mode}`",
        f"Target: `{compact_number(manifest['config']['games'])}` games in `{float(execution.get('target_hours', DEFAULT_TARGET_HOURS)):.1f}` hours",
        (
            f"Capacity: `{compact_number(execution.get('machines', 0))}` machine(s) x "
            f"`{float(execution.get('machine_rate', 0.0)):.2f}` games/sec = "
            f"`{float(execution.get('capacity_games_per_second', 0.0)):.2f}` games/sec"
        ),
        "",
        "Copy the checkout and generated plan folder to every machine, then run the matching command:",
        "",
    ]
    for row in assignments:
        lines.extend(
            [
                f"## Machine {row['machine']}",
                "",
                f"Shards `{row['start_shard']}-{row['end_shard']}` (`{row['start_id']}`..`{row['end_id']}`), `{compact_number(row['planned_games'])}` planned games.",
                "",
                "On a fresh worker checkout, create/reuse the virtual environment, install dependencies, validate card data, and preflight:",
                "",
                "```powershell",
                f"& .\\{manifest['paths']['setup_worker_script']} -Machine {row['machine']}",
                "```",
                "",
                "Preflight this machine before starting the long run:",
                "",
                "```powershell",
                f"& .\\{manifest['paths']['preflight_machine_script']} -Machine {row['machine']}",
                "```",
                "",
                "```powershell",
                f"& .\\{manifest['paths']['run_machine_script']} -Machine {row['machine']}",
                "```",
                "",
                "Package completed shard summaries for handoff:",
                "",
                "```powershell",
                f"& .\\{manifest['paths']['package_machine_script']} -Machine {row['machine']}",
                "```",
                "",
            ]
        )
    lines.extend(
        [
            "## Merge",
            "",
            "After every machine finishes, copy the generated zip files to the merge machine and import them:",
            "",
            "```powershell",
            f"& .\\{manifest['paths']['import_machine_script']} -ArchivePath .\\{manifest['paths']['handoff_dir']}\\*.zip",
            "```",
            "",
            "While workers are running, refresh status and optionally export it to the app directory:",
            "",
            "```powershell",
            f"& .\\{manifest['paths']['watch_status_script']} -AppDir <prototype-dir>",
            "```",
            "",
            "Then merge:",
            "",
            "```powershell",
            f"& .\\{manifest['paths']['merge_script']}",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def render_powershell_merge_script(manifest: dict[str, Any]) -> str:
    inputs = ", ".join(ps_quote(row["out_dir"]) for row in manifest["shards"])
    execution = manifest.get("execution", {})
    lines = [
        "param(",
        f"    [int]$Machines = {int(execution.get('machines', 5))},",
        f"    [double]$TargetHours = {float(execution.get('target_hours', DEFAULT_TARGET_HOURS)):.2f},",
        f"    [double]$MachineRate = {float(execution.get('machine_rate', 0.0)):.2f},",
        "    [string]$AppDir = ''",
        ")",
        "$ErrorActionPreference = 'Stop'",
        f"Set-Location -LiteralPath {ps_quote(manifest['repo_root'])}",
        f"$Python = {ps_quote(manifest['python'])}",
        "if (-not (Test-Path -LiteralPath $Python)) { throw \"Python path not found: $Python\" }",
        "$env:PYTHONHASHSEED = '0'",
        "$env:PYTHONUTF8 = '1'",
        f"$Inputs = @({inputs})",
        (
            "$MergeArgs = @('tools\\merge_benchmarks.py') + $Inputs + "
            f"@('--out-dir', {ps_quote(manifest['paths']['merged_dir'])}, '--slow-limit', "
            f"{ps_quote(str(manifest['config']['slow_limit']))})"
        ),
        "& $Python @MergeArgs",
        "if ($LASTEXITCODE -ne 0) { throw \"Merge failed with exit code $LASTEXITCODE\" }",
        (
            "$StatusArgs = @('tools\\benchmark_status.py', "
            f"{ps_quote(manifest['paths']['manifest'])}, "
            "'--machines', [string]$Machines, "
            "'--target-hours', [string]$TargetHours, "
            "'--out-json', "
            f"{ps_quote(manifest['paths']['status_json'])}, "
            "'--out-csv', "
            f"{ps_quote(manifest['paths']['status_csv'])})"
        ),
        "$StatusArgs += @('--machine-rate', [string]$MachineRate)",
        "& $Python @StatusArgs",
        "if ($LASTEXITCODE -ne 0) { throw \"Status refresh failed with exit code $LASTEXITCODE\" }",
        "if ($AppDir -ne '') {",
        (
            "    $ExportArgs = @('tools\\export_app_artifacts.py', "
            f"{ps_quote(manifest['paths']['manifest'])}, "
            "'--app-dir', $AppDir)"
        ),
        "    & $Python @ExportArgs",
        "    if ($LASTEXITCODE -ne 0) { throw \"App artifact export failed with exit code $LASTEXITCODE\" }",
        "}",
        f"Write-Host \"Merged summary written to {manifest['paths']['merged_dir']}\"",
        "",
    ]
    return "\n".join(lines)


def render_html(manifest: dict[str, Any]) -> str:
    def e(value: Any) -> str:
        return html.escape(str(value))

    totals = manifest["totals"]
    config = manifest["config"]
    execution = manifest.get("execution", {})
    metric_cards = [
        ("Planned Games", compact_number(totals["planned_games"])),
        ("Shards", compact_number(totals["planned_shards"])),
        ("Complete Shards", compact_number(totals["complete_shards"])),
        ("Succeeded Games", compact_number(totals["succeeded_games"])),
        ("Issues", compact_number(totals["issue_count"])),
        ("Target Rate", f"{execution.get('required_games_per_second', 0.0):.2f}/s"),
        ("Machines", compact_number(execution.get("machines", 0))),
        ("Capacity", f"{execution.get('capacity_games_per_second', 0.0):.2f}/s"),
        ("Observed Rate", f"{totals['observed_games_per_second']:.2f}/s"),
        ("Remaining ETA", format_duration(totals["estimated_remaining_wall_seconds"])),
        ("Total Estimate", format_duration(totals["estimated_total_wall_seconds"])),
        ("Target Estimate", format_duration(execution.get("estimated_wall_seconds", 0.0))),
    ]
    cards = "".join(
        f'<section class="metric"><span>{e(label)}</span><strong>{e(value)}</strong></section>'
        for label, value in metric_cards
    )
    shard_rows = []
    for row in manifest["shards"]:
        status = row["status"]
        command = " ".join(row["command"])
        shard_rows.append(
            "<tr>"
            f"<td><strong>{e(row['id'])}</strong><small>{e(row['out_dir'])}</small></td>"
            f"<td>{e(status['state'])}</td>"
            f"<td>{compact_number(row['games'])}</td>"
            f"<td>{e(row['seed_start'])} - {e(row['seed_end_exclusive'] - 1)}</td>"
            f"<td>{compact_number(status['succeeded'])}</td>"
            f"<td>{compact_number(status['failed'])} / {compact_number(status['timed_out'])}</td>"
            f"<td>{status['games_per_second']:.2f}/s</td>"
            f"<td>{format_duration(status.get('wall_seconds', 0.0))}</td>"
            f"<td><code>{e(command)}</code></td>"
            "</tr>"
        )

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>HSBRSIM Benchmark Plan</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f6f7f9;
      --panel: #fff;
      --ink: #17202a;
      --muted: #647282;
      --line: #d9e0e7;
      --blue: #2f6fed;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      background: var(--bg);
      color: var(--ink);
      font: 14px/1.45 system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    }}
    header {{
      padding: 28px 32px 20px;
      border-bottom: 1px solid var(--line);
      background: var(--panel);
    }}
    h1, h2 {{ margin: 0; letter-spacing: 0; }}
    h1 {{ font-size: 28px; }}
    h2 {{ font-size: 18px; margin-bottom: 14px; }}
    main {{ padding: 24px 32px 40px; }}
    .subline {{ color: var(--muted); margin-top: 6px; }}
    .metrics {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
      gap: 12px;
      margin-bottom: 24px;
    }}
    .metric {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 14px;
    }}
    .metric span {{ display: block; color: var(--muted); font-size: 12px; }}
    .metric strong {{ display: block; margin-top: 4px; font-size: 24px; }}
    section.panel {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
      margin-bottom: 18px;
      overflow-x: auto;
    }}
    table {{ border-collapse: collapse; width: 100%; min-width: 1120px; }}
    th, td {{
      border-bottom: 1px solid var(--line);
      padding: 9px 8px;
      text-align: right;
      vertical-align: top;
      white-space: nowrap;
    }}
    th:first-child, td:first-child, th:last-child, td:last-child {{ text-align: left; }}
    th {{ color: var(--muted); font-size: 12px; font-weight: 650; }}
    td small {{ display: block; color: var(--muted); margin-top: 2px; }}
    code {{ white-space: nowrap; color: var(--blue); }}
    .commands {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(280px, 1fr));
      gap: 12px;
    }}
    .command {{
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
      background: #fbfcfe;
    }}
    .command code {{ display: block; margin-top: 8px; overflow-x: auto; }}
    @media (max-width: 900px) {{
      header, main {{ padding-left: 18px; padding-right: 18px; }}
      h1 {{ font-size: 24px; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>HSBRSIM Benchmark Plan</h1>
    <div class="subline">
      {compact_number(config['games'])} games, seeds {e(config['seed_start'])} to {e(config['seed_end_exclusive'] - 1)},
      {compact_number(config['shards'])} shard(s), {compact_number(config['workers_per_shard'])} worker(s) per shard,
      {e(config['hero_selection'])} heroes, {compact_number(execution.get('machines', 0))} machine(s) for
      {execution.get('target_hours', DEFAULT_TARGET_HOURS):.1f}h target.
    </div>
  </header>
  <main>
    <div class="metrics">{cards}</div>
    <section class="panel">
      <h2>Run Commands</h2>
      <div class="commands">
        <div class="command">
          <strong>Run all pending shards</strong>
          <code>{e('& ' + manifest['paths']['run_script'])}</code>
        </div>
        <div class="command">
          <strong>Setup assigned worker</strong>
          <code>{e('& ' + manifest['paths']['setup_worker_script'] + ' -Machine 1')}</code>
        </div>
        <div class="command">
          <strong>Preflight assigned machine</strong>
          <code>{e('& ' + manifest['paths']['preflight_machine_script'] + ' -Machine 1')}</code>
        </div>
        <div class="command">
          <strong>Run a shard range</strong>
          <code>{e('& ' + manifest['paths']['run_script'] + ' -StartShard 1 -EndShard 10')}</code>
        </div>
        <div class="command">
          <strong>Run assigned machine</strong>
          <code>{e('& ' + manifest['paths']['run_machine_script'] + ' -Machine 1')}</code>
        </div>
        <div class="command">
          <strong>Package machine results</strong>
          <code>{e('& ' + manifest['paths']['package_machine_script'] + ' -Machine 1')}</code>
        </div>
        <div class="command">
          <strong>Import machine results</strong>
          <code>{e('& ' + manifest['paths']['import_machine_script'] + ' -ArchivePath ' + manifest['paths']['handoff_dir'] + '\\\\*.zip')}</code>
        </div>
        <div class="command">
          <strong>Merge finished shards</strong>
          <code>{e('& ' + manifest['paths']['merge_script'])}</code>
        </div>
        <div class="command">
          <strong>Machine command sheet</strong>
          <code>{e(manifest['paths']['machine_commands'])}</code>
        </div>
        <div class="command">
          <strong>Refresh app status export</strong>
          <code>{e('& ' + manifest['python'] + ' tools\\benchmark_status.py ' + manifest['paths']['manifest'] + ' --machines ' + str(execution.get('machines', 5)) + ' --target-hours ' + str(execution.get('target_hours', DEFAULT_TARGET_HOURS)) + ' --machine-rate ' + str(execution.get('machine_rate', 0.0)) + ' --out-json ' + manifest['paths']['status_json'] + ' --out-csv ' + manifest['paths']['status_csv'])}</code>
        </div>
        <div class="command">
          <strong>Watch live status</strong>
          <code>{e('& ' + manifest['paths']['watch_status_script'] + ' -AppDir <prototype-dir>')}</code>
        </div>
        <div class="command">
          <strong>Export app artifacts</strong>
          <code>{e('& ' + manifest['python'] + ' tools\\export_app_artifacts.py ' + manifest['paths']['manifest'] + ' --app-dir <prototype-dir> --allow-missing-summary')}</code>
        </div>
      </div>
    </section>
    <section class="panel">
      <h2>Shard Status</h2>
      <table>
        <thead>
          <tr>
            <th>Shard</th><th>Status</th><th>Games</th><th>Seeds</th><th>Succeeded</th><th>Failed / Timeout</th><th>Rate</th><th>Wall</th><th>Command</th>
          </tr>
        </thead>
        <tbody>{''.join(shard_rows)}</tbody>
      </table>
    </section>
  </main>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    default_workers = max(1, (os.cpu_count() or 2) - 1)
    timestamp = time.strftime("%Y%m%d-%H%M%S")
    parser = argparse.ArgumentParser(description="Create a deterministic HSBRSIM benchmark shard plan.")
    parser.add_argument("--games", type=positive_int, default=20_000_000)
    parser.add_argument("--seed-start", type=int, default=0)
    parser.add_argument("--shard-size", type=positive_int, default=100_000)
    parser.add_argument("--workers", type=positive_int, default=default_workers)
    parser.add_argument("--max-turns", type=positive_int, default=50)
    parser.add_argument("--game-timeout-seconds", type=float, default=30.0)
    parser.add_argument("--out-dir", type=Path, default=Path("benchmark_runs") / f"plan-{timestamp}")
    parser.add_argument("--python", type=Path, default=Path(".venv") / "Scripts" / "python.exe")
    parser.add_argument("--hero-ids", nargs=8, default=DEFAULT_HERO_IDS)
    parser.add_argument("--hero-selection", choices=["fixed", "rotate", "sample"], default="fixed")
    parser.add_argument(
        "--policy",
        choices=["strategic", "greedy"],
        default="strategic",
        help="Recruit-phase bot policy to pass to each benchmark shard.",
    )
    parser.add_argument(
        "--policy-weights",
        type=Path,
        default=None,
        help="Optional JSON weights produced by tools\\train_self_play.py for strategic benchmark shards.",
    )
    parser.add_argument("--hero-pool-file", type=Path, default=None)
    parser.add_argument("--real-only", action="store_true", help="Exclude EXAMPLE/TOKEN/BGDUO IDs from benchmark hero pools.")
    parser.add_argument("--no-anomaly", action="store_true")
    parser.add_argument("--include-board-cards", action="store_true")
    parser.add_argument("--no-decisions", action="store_true")
    parser.add_argument("--keep-jsonl", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--progress-every", type=int, default=1000)
    parser.add_argument("--slow-limit", type=positive_int, default=25)
    parser.add_argument("--target-hours", type=float, default=DEFAULT_TARGET_HOURS)
    parser.add_argument("--machine-rate", type=float, default=0.0, help="Override measured games/sec per machine for generated status defaults")
    parser.add_argument("--machines", type=int, default=0, help="Override generated machine count; default computes the count needed for --target-hours")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.resume:
        args.keep_jsonl = True
    if args.target_hours <= 0:
        raise SystemExit("--target-hours must be greater than zero")
    if args.machine_rate < 0:
        raise SystemExit("--machine-rate must be zero or greater")
    if args.machines < 0:
        raise SystemExit("--machines must be zero or greater")
    if args.policy != "strategic" and args.policy_weights is not None:
        raise SystemExit("--policy-weights is only valid with --policy strategic")
    source_hero_pool = (
        list(args.hero_ids)
        if args.hero_selection == "fixed" and args.hero_pool_file is None
        else load_hero_pool(args.hero_pool_file)
    )
    args.excluded_hero_pool_ids = inactive_benchmark_ids(source_hero_pool) if args.real_only else []
    if args.real_only and args.hero_selection == "fixed" and args.excluded_hero_pool_ids:
        raise SystemExit(
            "--real-only fixed hero plans cannot include inactive/test hero ids: "
            + ", ".join(args.excluded_hero_pool_ids)
        )
    args.hero_pool = [card_id for card_id in source_hero_pool if is_real_benchmark_card_id(card_id)] if args.real_only else source_hero_pool
    args.hero_pool_source_size = len(source_hero_pool)
    if len(args.hero_pool) < 8:
        raise SystemExit(f"Hero pool must contain at least 8 active real hero ids; got {len(args.hero_pool)}")
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "shards").mkdir(parents=True, exist_ok=True)

    shards = build_shards(args)
    manifest = build_manifest(args, shards)
    manifest_path = args.out_dir / "manifest.json"
    setup_worker_script_path = args.out_dir / "setup_worker.ps1"
    preflight_machine_script_path = args.out_dir / "preflight_machine.ps1"
    run_script_path = args.out_dir / "run_all.ps1"
    run_machine_script_path = args.out_dir / "run_machine.ps1"
    package_machine_script_path = args.out_dir / "package_machine.ps1"
    import_machine_script_path = args.out_dir / "import_machine.ps1"
    watch_status_script_path = args.out_dir / "watch_status.ps1"
    merge_script_path = args.out_dir / "merge.ps1"
    machine_commands_path = args.out_dir / "machine-commands.md"
    html_path = args.out_dir / "index.html"

    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    setup_worker_script_path.write_text(render_powershell_setup_script(manifest), encoding="utf-8")
    preflight_machine_script_path.write_text(render_powershell_preflight_script(manifest), encoding="utf-8")
    run_script_path.write_text(render_powershell_run_script(manifest), encoding="utf-8")
    run_machine_script_path.write_text(render_powershell_machine_script(manifest), encoding="utf-8")
    package_machine_script_path.write_text(render_powershell_package_script(manifest), encoding="utf-8")
    import_machine_script_path.write_text(render_powershell_import_script(manifest), encoding="utf-8")
    watch_status_script_path.write_text(render_powershell_watch_status_script(manifest), encoding="utf-8")
    merge_script_path.write_text(render_powershell_merge_script(manifest), encoding="utf-8")
    machine_commands_path.write_text(render_machine_commands(manifest), encoding="utf-8")
    html_path.write_text(render_html(manifest), encoding="utf-8")

    print(f"wrote {manifest_path}")
    print(f"wrote {setup_worker_script_path}")
    print(f"wrote {preflight_machine_script_path}")
    print(f"wrote {run_script_path}")
    print(f"wrote {run_machine_script_path}")
    print(f"wrote {package_machine_script_path}")
    print(f"wrote {import_machine_script_path}")
    print(f"wrote {watch_status_script_path}")
    print(f"wrote {merge_script_path}")
    print(f"wrote {machine_commands_path}")
    print(f"wrote {html_path}")
    print(
        f"planned_games={manifest['totals']['planned_games']} "
        f"shards={manifest['totals']['planned_shards']} "
        f"shard_size={manifest['config']['shard_size']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
