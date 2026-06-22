from __future__ import annotations

import argparse
import html
import json
import math
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


INACTIVE_BENCHMARK_PREFIXES = ("EXAMPLE_", "TOKEN_", "BGDUO_")


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def summary_path(path: Path) -> Path:
    return path / "summary.json" if path.is_dir() else path


def read_summary(path: Path) -> dict[str, Any]:
    resolved = summary_path(path)
    with resolved.open("r", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"{resolved} must contain a JSON object")
    if not isinstance(value.get("totals"), dict):
        raise ValueError(f"{resolved} missing totals object")
    if not isinstance(value.get("heroes"), list):
        raise ValueError(f"{resolved} missing heroes array")
    return value


def inactive_ids(values: list[str]) -> list[str]:
    return sorted(
        {
            str(value)
            for value in values
            if str(value).startswith(INACTIVE_BENCHMARK_PREFIXES)
        }
    )


def number(value: Any, default: float = 0.0) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if math.isfinite(float(value)):
            return float(value)
    return default


def ratio(numerator: float, denominator: float) -> float:
    return numerator / denominator if denominator else 0.0


def pct(value: float) -> str:
    return f"{value * 100:.2f}%"


def fmt(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, float):
        if abs(value) >= 1000:
            return f"{value:,.2f}"
        return f"{value:.4f}"
    return str(value)


def run_overview(summary: dict[str, Any], label: str, source: Path) -> dict[str, Any]:
    totals = summary.get("totals", {})
    config = summary.get("config", {})
    hero_ids = [str(row.get("hero_id", "")) for row in summary.get("heroes", [])]
    fixed_ids = [str(value) for value in config.get("hero_ids", [])]
    excluded_ids = [str(value) for value in config.get("excluded_hero_pool_ids", [])]
    succeeded = int(number(totals.get("succeeded")))
    expected = int(number(totals.get("expected_games")))
    return {
        "label": label,
        "source": str(source),
        "expected_games": expected,
        "succeeded": succeeded,
        "failed": int(number(totals.get("failed"))),
        "timed_out": int(number(totals.get("timed_out"))),
        "worker_crashes": int(number(totals.get("worker_crashes"))),
        "success_rate": ratio(succeeded, expected),
        "wall_seconds": number(totals.get("wall_seconds")),
        "games_per_second": number(totals.get("games_per_second")),
        "queue_truncations": int(number(totals.get("queue_truncations"))),
        "games_with_queue_truncation": int(number(totals.get("games_with_queue_truncation"))),
        "queue_truncation_game_rate": ratio(
            number(totals.get("games_with_queue_truncation")), succeeded
        ),
        "hero_selection": config.get("hero_selection", ""),
        "real_only": bool(config.get("real_only", False)),
        "hero_pool_size": int(number(config.get("hero_pool_size"))),
        "hero_pool_source_size": int(number(config.get("hero_pool_source_size"))),
        "inactive_hero_ids": inactive_ids(hero_ids + fixed_ids),
        "excluded_hero_pool_ids": excluded_ids,
        "hero_rows": len(summary.get("heroes", [])),
        "composition_rows": len(summary.get("compositions", [])),
    }


def metric_delta(
    name: str,
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    key: str,
    *,
    percent: bool = False,
) -> dict[str, Any]:
    left = number(baseline.get(key))
    right = number(candidate.get(key))
    delta = right - left
    return {
        "name": name,
        "key": key,
        "baseline": left,
        "candidate": right,
        "delta": delta,
        "pct_delta": ratio(delta, left) if left else None,
        "format": "percent" if percent else "number",
    }


def slim_hero(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "hero_id": row.get("hero_id", ""),
        "name": row.get("name", row.get("hero_id", "")),
        "games": int(number(row.get("games"))),
        "wins": int(number(row.get("wins"))),
        "win_rate": number(row.get("win_rate")),
        "top4": int(number(row.get("top4"))),
        "top4_rate": number(row.get("top4_rate")),
        "avg_placement": number(row.get("avg_placement")),
        "avg_health": number(row.get("avg_health")),
        "avg_tier": number(row.get("avg_tier")),
    }


def slim_comp(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "key": row.get("key", ""),
        "label": row.get("label", row.get("key", "")),
        "games": int(number(row.get("games"))),
        "wins": int(number(row.get("wins"))),
        "win_rate": number(row.get("win_rate")),
        "top4": int(number(row.get("top4"))),
        "top4_rate": number(row.get("top4_rate")),
        "avg_placement": number(row.get("avg_placement")),
        "avg_board_size": number(row.get("avg_board_size")),
    }


def top_rows(
    rows: list[dict[str, Any]],
    mapper: Any,
    sort_key: str,
    limit: int,
    min_games: int,
    reverse: bool = True,
) -> list[dict[str, Any]]:
    mapped = [mapper(row) for row in rows]
    eligible = [row for row in mapped if int(row.get("games", 0)) >= min_games]
    return sorted(
        eligible,
        key=lambda row: (
            number(row.get(sort_key)),
            int(row.get("games", 0)),
            str(row.get("name") or row.get("label") or row.get("key") or row.get("hero_id")),
        ),
        reverse=reverse,
    )[:limit]


def overlap_deltas(
    baseline_rows: list[dict[str, Any]],
    candidate_rows: list[dict[str, Any]],
    mapper: Any,
    id_key: str,
    limit: int,
    min_games: int,
) -> list[dict[str, Any]]:
    baseline = {
        str(row[id_key]): row
        for row in (mapper(item) for item in baseline_rows)
        if str(row.get(id_key, "")) and int(row.get("games", 0)) >= min_games
    }
    candidate = {
        str(row[id_key]): row
        for row in (mapper(item) for item in candidate_rows)
        if str(row.get(id_key, "")) and int(row.get("games", 0)) >= min_games
    }
    rows = []
    for key in sorted(set(baseline) & set(candidate)):
        left = baseline[key]
        right = candidate[key]
        label = right.get("name") or right.get("label") or left.get("name") or left.get("label") or key
        rows.append(
            {
                id_key: key,
                "label": label,
                "baseline_games": int(left.get("games", 0)),
                "candidate_games": int(right.get("games", 0)),
                "baseline_win_rate": number(left.get("win_rate")),
                "candidate_win_rate": number(right.get("win_rate")),
                "win_rate_delta": number(right.get("win_rate")) - number(left.get("win_rate")),
                "baseline_top4_rate": number(left.get("top4_rate")),
                "candidate_top4_rate": number(right.get("top4_rate")),
                "top4_rate_delta": number(right.get("top4_rate")) - number(left.get("top4_rate")),
                "baseline_avg_placement": number(left.get("avg_placement")),
                "candidate_avg_placement": number(right.get("avg_placement")),
                "avg_placement_delta": number(right.get("avg_placement"))
                - number(left.get("avg_placement")),
            }
        )
    return sorted(rows, key=lambda row: abs(number(row.get("top4_rate_delta"))), reverse=True)[:limit]


def build_comparison(
    baseline: dict[str, Any],
    candidate: dict[str, Any],
    baseline_label: str,
    candidate_label: str,
    baseline_path: Path,
    candidate_path: Path,
    limit: int,
    min_hero_games: int,
    min_comp_games: int,
) -> dict[str, Any]:
    baseline_overview = run_overview(baseline, baseline_label, baseline_path)
    candidate_overview = run_overview(candidate, candidate_label, candidate_path)
    metric_deltas = [
        metric_delta("Successful games", baseline_overview, candidate_overview, "succeeded"),
        metric_delta("Success rate", baseline_overview, candidate_overview, "success_rate", percent=True),
        metric_delta("Games per second", baseline_overview, candidate_overview, "games_per_second"),
        metric_delta("Wall seconds", baseline_overview, candidate_overview, "wall_seconds"),
        metric_delta("Queue truncations", baseline_overview, candidate_overview, "queue_truncations"),
        metric_delta(
            "Games with queue truncation",
            baseline_overview,
            candidate_overview,
            "games_with_queue_truncation",
        ),
        metric_delta(
            "Queue truncation game rate",
            baseline_overview,
            candidate_overview,
            "queue_truncation_game_rate",
            percent=True,
        ),
        metric_delta("Hero rows", baseline_overview, candidate_overview, "hero_rows"),
        metric_delta("Composition rows", baseline_overview, candidate_overview, "composition_rows"),
    ]

    return {
        "metadata": {
            "generated_at": utc_timestamp(),
            "tool": "hsbrsim benchmark comparison",
            "baseline_summary": str(baseline_path),
            "candidate_summary": str(candidate_path),
        },
        "runs": {
            "baseline": baseline_overview,
            "candidate": candidate_overview,
        },
        "metric_deltas": metric_deltas,
        "heroes": {
            "baseline_top_win_rate": top_rows(
                baseline.get("heroes", []), slim_hero, "win_rate", limit, min_hero_games
            ),
            "candidate_top_win_rate": top_rows(
                candidate.get("heroes", []), slim_hero, "win_rate", limit, min_hero_games
            ),
            "baseline_top_top4_rate": top_rows(
                baseline.get("heroes", []), slim_hero, "top4_rate", limit, min_hero_games
            ),
            "candidate_top_top4_rate": top_rows(
                candidate.get("heroes", []), slim_hero, "top4_rate", limit, min_hero_games
            ),
            "overlap_deltas": overlap_deltas(
                baseline.get("heroes", []),
                candidate.get("heroes", []),
                slim_hero,
                "hero_id",
                limit,
                min_hero_games,
            ),
        },
        "compositions": {
            "baseline_top_win_rate": top_rows(
                baseline.get("compositions", []), slim_comp, "win_rate", limit, min_comp_games
            ),
            "candidate_top_win_rate": top_rows(
                candidate.get("compositions", []), slim_comp, "win_rate", limit, min_comp_games
            ),
            "baseline_top_top4_rate": top_rows(
                baseline.get("compositions", []), slim_comp, "top4_rate", limit, min_comp_games
            ),
            "candidate_top_top4_rate": top_rows(
                candidate.get("compositions", []), slim_comp, "top4_rate", limit, min_comp_games
            ),
            "overlap_deltas": overlap_deltas(
                baseline.get("compositions", []),
                candidate.get("compositions", []),
                slim_comp,
                "key",
                limit,
                min_comp_games,
            ),
        },
        "notes": [
            "Hero deltas are only computed where the same hero id appears in both runs.",
            "Composition deltas compare shared composition keys and are more useful across different hero pools.",
            "The baseline can intentionally contain inactive/test heroes; the candidate should not when real_only is true.",
        ],
    }


def e(value: Any) -> str:
    return html.escape(str(value), quote=True)


def render_metric_value(row: dict[str, Any], key: str) -> str:
    value = row.get(key)
    if row.get("format") == "percent" and value is not None:
        return pct(number(value))
    return fmt(value)


def render_table(headers: list[str], rows: list[list[Any]]) -> str:
    if not rows:
        return "<p class=\"empty\">No comparable rows.</p>"
    header_html = "".join(f"<th>{e(header)}</th>" for header in headers)
    body = []
    for row in rows:
        body.append("<tr>" + "".join(f"<td>{e(cell)}</td>" for cell in row) + "</tr>")
    return f"<table><thead><tr>{header_html}</tr></thead><tbody>{''.join(body)}</tbody></table>"


def hero_table(rows: list[dict[str, Any]]) -> str:
    return render_table(
        ["Hero", "Games", "Win", "Top 4", "Avg Place", "Avg Tier"],
        [
            [
                row.get("name"),
                fmt(row.get("games")),
                pct(number(row.get("win_rate"))),
                pct(number(row.get("top4_rate"))),
                fmt(row.get("avg_placement")),
                fmt(row.get("avg_tier")),
            ]
            for row in rows
        ],
    )


def comp_table(rows: list[dict[str, Any]]) -> str:
    return render_table(
        ["Composition", "Games", "Win", "Top 4", "Avg Place", "Avg Board"],
        [
            [
                row.get("label"),
                fmt(row.get("games")),
                pct(number(row.get("win_rate"))),
                pct(number(row.get("top4_rate"))),
                fmt(row.get("avg_placement")),
                fmt(row.get("avg_board_size")),
            ]
            for row in rows
        ],
    )


def delta_table(rows: list[dict[str, Any]], id_label: str) -> str:
    return render_table(
        [id_label, "Base Games", "Real Games", "Win Delta", "Top 4 Delta", "Place Delta"],
        [
            [
                row.get("label"),
                fmt(row.get("baseline_games")),
                fmt(row.get("candidate_games")),
                pct(number(row.get("win_rate_delta"))),
                pct(number(row.get("top4_rate_delta"))),
                fmt(row.get("avg_placement_delta")),
            ]
            for row in rows
        ],
    )


def render_html(comparison: dict[str, Any]) -> str:
    base = comparison["runs"]["baseline"]
    real = comparison["runs"]["candidate"]
    metrics = comparison["metric_deltas"]
    heroes = comparison["heroes"]
    comps = comparison["compositions"]
    notes = comparison["notes"]
    metric_rows = []
    for row in metrics:
        metric_rows.append(
            [
                row["name"],
                render_metric_value(row, "baseline"),
                render_metric_value(row, "candidate"),
                render_metric_value(row, "delta"),
                "" if row.get("pct_delta") is None else pct(number(row.get("pct_delta"))),
            ]
        )
    overview_rows = [
        ["Label", base["label"], real["label"]],
        ["Real only", fmt(base["real_only"]), fmt(real["real_only"])],
        ["Hero selection", base["hero_selection"], real["hero_selection"]],
        ["Hero pool", fmt(base["hero_pool_size"]), fmt(real["hero_pool_size"])],
        ["Hero source pool", fmt(base["hero_pool_source_size"]), fmt(real["hero_pool_source_size"])],
        ["Inactive hero IDs in output", ", ".join(base["inactive_hero_ids"]), ", ".join(real["inactive_hero_ids"])],
        ["Excluded inactive IDs", ", ".join(base["excluded_hero_pool_ids"]), ", ".join(real["excluded_hero_pool_ids"])],
    ]
    note_html = "".join(f"<li>{e(note)}</li>" for note in notes)
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>HSBRSIM Benchmark Comparison</title>
  <style>
    :root {{
      color-scheme: light;
      --bg: #f7f7f4;
      --panel: #ffffff;
      --ink: #1f2933;
      --muted: #5d6875;
      --line: #d9dedb;
      --accent: #0f766e;
      --accent-2: #a16207;
    }}
    body {{
      margin: 0;
      font-family: Inter, Segoe UI, Arial, sans-serif;
      background: var(--bg);
      color: var(--ink);
    }}
    main {{
      max-width: 1320px;
      margin: 0 auto;
      padding: 32px 24px 56px;
    }}
    h1 {{
      margin: 0 0 6px;
      font-size: 30px;
      line-height: 1.15;
      letter-spacing: 0;
    }}
    h2 {{
      margin: 30px 0 12px;
      font-size: 18px;
      letter-spacing: 0;
    }}
    p, li {{
      color: var(--muted);
      line-height: 1.5;
    }}
    .summary {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 12px;
      margin-top: 20px;
    }}
    .run {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 16px;
    }}
    .run strong {{
      display: block;
      font-size: 17px;
      margin-bottom: 10px;
    }}
    .stats {{
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 10px;
    }}
    .stat {{
      border-left: 3px solid var(--accent);
      padding-left: 10px;
      min-width: 0;
    }}
    .stat span {{
      display: block;
      color: var(--muted);
      font-size: 12px;
    }}
    .stat b {{
      display: block;
      font-size: 18px;
      margin-top: 2px;
      overflow-wrap: anywhere;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 18px;
      align-items: start;
    }}
    table {{
      width: 100%;
      border-collapse: collapse;
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      overflow: hidden;
      font-size: 13px;
    }}
    th, td {{
      padding: 9px 10px;
      border-bottom: 1px solid var(--line);
      text-align: left;
      vertical-align: top;
    }}
    th {{
      background: #edf2ef;
      color: #26343f;
      font-weight: 650;
      white-space: nowrap;
    }}
    tr:last-child td {{
      border-bottom: 0;
    }}
    .empty {{
      background: var(--panel);
      border: 1px solid var(--line);
      border-radius: 8px;
      padding: 12px;
    }}
    .source {{
      overflow-wrap: anywhere;
      font-size: 12px;
      color: var(--muted);
      margin-top: 8px;
    }}
    @media (max-width: 900px) {{
      main {{
        padding: 20px 12px 40px;
      }}
      .summary, .grid {{
        grid-template-columns: 1fr;
      }}
      .stats {{
        grid-template-columns: 1fr;
      }}
      table {{
        display: block;
        overflow-x: auto;
      }}
    }}
  </style>
</head>
<body>
<main>
  <h1>HSBRSIM Benchmark Comparison</h1>
  <p>Generated {e(comparison["metadata"]["generated_at"])}. Baseline and real-only artifacts are kept separate.</p>

  <section class="summary">
    <div class="run">
      <strong>{e(base["label"])}</strong>
      <div class="stats">
        <div class="stat"><span>Games</span><b>{e(fmt(base["succeeded"]))}</b></div>
        <div class="stat"><span>Rate</span><b>{e(fmt(base["games_per_second"]))}/s</b></div>
        <div class="stat"><span>Real Only</span><b>{e(fmt(base["real_only"]))}</b></div>
      </div>
      <div class="source">{e(base["source"])}</div>
    </div>
    <div class="run">
      <strong>{e(real["label"])}</strong>
      <div class="stats">
        <div class="stat"><span>Games</span><b>{e(fmt(real["succeeded"]))}</b></div>
        <div class="stat"><span>Rate</span><b>{e(fmt(real["games_per_second"]))}/s</b></div>
        <div class="stat"><span>Real Only</span><b>{e(fmt(real["real_only"]))}</b></div>
      </div>
      <div class="source">{e(real["source"])}</div>
    </div>
  </section>

  <h2>Run Setup</h2>
  {render_table(["Field", e(base["label"]), e(real["label"])], overview_rows)}

  <h2>Health And Throughput</h2>
  {render_table(["Metric", e(base["label"]), e(real["label"]), "Delta", "Delta %"], metric_rows)}

  <h2>Top Heroes By Win Rate</h2>
  <div class="grid">
    <section>{hero_table(heroes["baseline_top_win_rate"])}</section>
    <section>{hero_table(heroes["candidate_top_win_rate"])}</section>
  </div>

  <h2>Top Heroes By Top 4 Rate</h2>
  <div class="grid">
    <section>{hero_table(heroes["baseline_top_top4_rate"])}</section>
    <section>{hero_table(heroes["candidate_top_top4_rate"])}</section>
  </div>

  <h2>Hero Overlap Deltas</h2>
  {delta_table(heroes["overlap_deltas"], "Hero")}

  <h2>Top Compositions By Win Rate</h2>
  <div class="grid">
    <section>{comp_table(comps["baseline_top_win_rate"])}</section>
    <section>{comp_table(comps["candidate_top_win_rate"])}</section>
  </div>

  <h2>Top Compositions By Top 4 Rate</h2>
  <div class="grid">
    <section>{comp_table(comps["baseline_top_top4_rate"])}</section>
    <section>{comp_table(comps["candidate_top_top4_rate"])}</section>
  </div>

  <h2>Composition Overlap Deltas</h2>
  {delta_table(comps["overlap_deltas"], "Composition")}

  <h2>Notes</h2>
  <ul>{note_html}</ul>
</main>
</body>
</html>
"""


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Compare two HSBRSIM merged benchmark summaries.")
    parser.add_argument("--baseline", type=Path, required=True, help="Baseline summary.json or merged directory")
    parser.add_argument("--candidate", type=Path, required=True, help="Candidate summary.json or merged directory")
    parser.add_argument("--baseline-label", default="Fake/fixed 200k")
    parser.add_argument("--candidate-label", default="Real-only 200k")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=15)
    parser.add_argument("--min-hero-games", type=int, default=100)
    parser.add_argument("--min-comp-games", type=int, default=100)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    baseline_path = summary_path(args.baseline)
    candidate_path = summary_path(args.candidate)
    baseline = read_summary(baseline_path)
    candidate = read_summary(candidate_path)
    comparison = build_comparison(
        baseline,
        candidate,
        args.baseline_label,
        args.candidate_label,
        baseline_path,
        candidate_path,
        args.limit,
        args.min_hero_games,
        args.min_comp_games,
    )
    args.out_dir.mkdir(parents=True, exist_ok=True)
    comparison_path = args.out_dir / "comparison.json"
    html_path = args.out_dir / "index.html"
    baseline_copy = args.out_dir / "baseline-summary.json"
    candidate_copy = args.out_dir / "candidate-summary.json"
    comparison_path.write_text(json.dumps(comparison, indent=2, sort_keys=True), encoding="utf-8")
    html_path.write_text(render_html(comparison), encoding="utf-8")
    shutil.copy2(baseline_path, baseline_copy)
    shutil.copy2(candidate_path, candidate_copy)
    print(f"wrote {comparison_path}")
    print(f"wrote {html_path}")
    print(f"copied {baseline_path} -> {baseline_copy}")
    print(f"copied {candidate_path} -> {candidate_copy}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
