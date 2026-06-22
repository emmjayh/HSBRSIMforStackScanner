import argparse
import html
import json
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hsrl.core.enums import GameTag, PlayState, Race, State
from hsrl.core.game import Game
from hsrl.core.actions import Action
from tools.evaluate_policy_ab import PolicyConfig, assignment_for_seat, build_policy, load_weights
from tools.run_benchmark import (
    DEFAULT_HERO_IDS,
    load_hero_pool as load_benchmark_hero_pool,
    load_policy_weights as load_benchmark_policy_weights,
    rank_players as benchmark_rank_players,
    select_hero_ids as select_benchmark_hero_ids,
)
from tools.train_self_play import import_card_registries, load_real_hero_pool, rank_players, sample_hero_ids


def entity_card(entity: Any) -> dict[str, Any]:
    if entity is None or not hasattr(entity, "get_tag"):
        return {"card_id": None, "name": None, "entity_id": None}
    return {
        "card_id": entity.get_tag(GameTag.CARD_ID, ""),
        "name": entity.get_tag(GameTag.NAME, entity.get_tag(GameTag.CARD_ID, "")),
        "entity_id": getattr(entity, "entity_id", None),
    }


def seat_for_player(game: Game, player: Any) -> int | None:
    if player is None:
        return None
    try:
        return game.players.index(player) + 1
    except ValueError:
        return None


def race_name(minion: Any) -> str | None:
    race = getattr(minion, "race", None)
    if not isinstance(race, Race):
        try:
            race = Race(minion.get_tag(GameTag.RACE, Race.NONE))
        except ValueError:
            race = Race.NONE
    return race.name.lower() if race not in (Race.INVALID, Race.NONE) else None


def buff_breakdown(minion: Any) -> dict[str, Any]:
    permanent_atk = permanent_health = temporary_atk = temporary_health = 0
    permanent_count = temporary_count = 0
    largest = []
    for buff in getattr(minion, "_buffs", []):
        atk = int(buff.get_tag(GameTag.ATK, 0) or 0)
        health = int(buff.get_tag(GameTag.HEALTH, 0) or 0)
        temporary = bool(getattr(buff, "temporary", False))
        if temporary:
            temporary_atk += atk
            temporary_health += health
            temporary_count += 1
        else:
            permanent_atk += atk
            permanent_health += health
            permanent_count += 1
        largest.append(
            {
                "atk": atk,
                "health": health,
                "temporary": temporary,
                "stats": atk + health,
            }
        )
    largest.sort(key=lambda row: row["stats"], reverse=True)
    return {
        "permanent_atk": permanent_atk,
        "permanent_health": permanent_health,
        "temporary_atk": temporary_atk,
        "temporary_health": temporary_health,
        "permanent_count": permanent_count,
        "temporary_count": temporary_count,
        "largest": largest[:8],
    }


def minion_row(game: Game, minion: Any, position: int) -> dict[str, Any]:
    row = entity_card(minion)
    atk = int(getattr(minion, "atk", minion.get_tag(GameTag.ATK, 0)) or 0)
    health = int(getattr(minion, "health", minion.get_tag(GameTag.HEALTH, 0)) or 0)
    row.update(
        {
            "position": position,
            "seat": seat_for_player(game, getattr(minion, "controller", None)),
            "race": race_name(minion),
            "tier": int(getattr(minion, "tech_level", minion.get_tag(GameTag.TECH_LEVEL, 0)) or 0),
            "atk": atk,
            "health": health,
            "stats": atk + health,
            "golden": bool(minion.get_tag(GameTag.GOLDEN, False)),
            "buffs": buff_breakdown(minion),
        }
    )
    return row


def player_snapshot(game: Game, player: Any, seat: int) -> dict[str, Any]:
    board = [
        minion_row(game, minion, position)
        for position, minion in enumerate(player.get_board_minions())
    ]
    board.sort(key=lambda row: row["position"])
    max_minion = max(board, key=lambda row: row["stats"], default=None)
    spacefarers = [row for row in board if row["card_id"] in ("BG31_820", "BG31_820_G")]
    listener_counts = Counter()
    for entity, listener in getattr(game, "_event_listeners", []):
        if getattr(entity, "controller", entity) is player:
            listener_counts[listener.event_name] += 1
    return {
        "seat": seat,
        "hero_id": player.get_tag(GameTag.CARD_ID, ""),
        "hero_name": player.get_tag(GameTag.NAME, player.get_tag(GameTag.CARD_ID, "")),
        "health": int(player.health),
        "armor": int(player.armor),
        "alive": bool(player.is_alive),
        "placement_order": getattr(player, "_death_order", None),
        "tier": int(player.tavern_tier),
        "gold": int(player.gold),
        "max_gold": int(player.get_tag(GameTag.MAX_GOLD, 0) or 0),
        "hand_size": len(player.hand),
        "tavern_size": len(player.tavern),
        "board_size": len(board),
        "max_minion": max_minion,
        "spacefarers": spacefarers,
        "board": board,
        "listener_counts": dict(sorted(listener_counts.items())),
        "trinkets": [entity_card(t) for t in getattr(player, "trinkets", [])],
    }


def snapshot(game: Game, label: str, completed_turn: int | None = None) -> dict[str, Any]:
    return {
        "label": label,
        "game_turn": int(game.turn),
        "completed_turn": completed_turn,
        "state": getattr(game.state, "name", str(game.state)),
        "players": [
            player_snapshot(game, player, seat)
            for seat, player in enumerate(game.players, start=1)
        ],
    }


def install_instrumentation(game: Game, event_limit: int) -> dict[str, Any]:
    state: dict[str, Any] = {
        "events": [],
        "buff_events": [],
        "queued_buffs": [],
        "actions": [],
        "_action_stack": [],
        "truncated_events": 0,
        "truncated_actions": 0,
    }

    def append_limited(key: str, row: dict[str, Any], trunc_key: str) -> None:
        if len(state[key]) < event_limit:
            state[key].append(row)
        else:
            state[trunc_key] += 1

    original_broadcast = game.broadcast

    def active_action_context() -> dict[str, Any]:
        stack = state.get("_action_stack") or []
        return stack[-1] if stack else {}

    def broadcast(event_name: str, *args: Any) -> None:
        if event_name in {"TAVERN_SPELL_CAST", "ADD_TO_HAND", "GOLD_SPENT", "MINION_BOUGHT"}:
            player = None
            payload = {}
            if event_name == "TAVERN_SPELL_CAST" and len(args) >= 2:
                payload["card"] = entity_card(args[0])
                player = args[1]
            elif event_name == "ADD_TO_HAND" and len(args) >= 2:
                player = args[0]
                payload["card"] = entity_card(args[1])
            elif event_name == "GOLD_SPENT" and len(args) >= 2:
                player = args[0]
                payload["amount"] = int(args[1] or 0)
            elif event_name == "MINION_BOUGHT" and len(args) >= 2:
                payload["card"] = entity_card(args[0])
                player = args[1]
            append_limited(
                "events",
                {
                    "turn": int(game.turn),
                    "event": event_name,
                    "seat": seat_for_player(game, player),
                    **payload,
                },
                "truncated_events",
            )
        if event_name == "BUFF" and len(args) >= 3:
            target, atk, health = args[0], args[1], args[2]
            controller = getattr(target, "controller", None)
            context = active_action_context()
            row = {
                "turn": int(game.turn),
                "seat": seat_for_player(game, controller),
                "action": context.get("action"),
                "source": context.get("source", entity_card(None)),
                "source_was_explicit": bool(context.get("source_was_explicit", False)),
                "source_origin": context.get("source_origin", "unknown"),
                "target": entity_card(target),
                "target_position": getattr(target, "zone_position", None),
                "target_race": race_name(target),
                "atk": int(atk or 0),
                "health": int(health or 0),
                "target_stats_after": {
                    "atk": int(getattr(target, "atk", 0) or 0),
                    "health": int(getattr(target, "health", 0) or 0),
                },
            }
            append_limited("buff_events", row, "truncated_events")
        return original_broadcast(event_name, *args)

    game.broadcast = broadcast

    original_queue_action = game.queue_action
    original_action_trigger = Action.trigger

    def trigger(action_self: Any, source: Any, game_ref: Game, target: Any = None) -> None:
        if game_ref is not game:
            return original_action_trigger(action_self, source, game_ref, target)
        source_was_explicit = bool(getattr(action_self, "_inspection_source_was_explicit", True))
        source_card = getattr(action_self, "_inspection_source_card", None)
        if source_card is None:
            source_card = entity_card(source) if source_was_explicit else entity_card(None)
        source_origin = getattr(
            action_self,
            "_inspection_source_origin",
            "explicit" if source_was_explicit else "unknown",
        )
        state["_action_stack"].append(
            {
                "action": action_self.__class__.__name__,
                "source": source_card,
                "source_was_explicit": source_was_explicit,
                "source_origin": source_origin,
                "target": entity_card(target),
            }
        )
        try:
            return original_action_trigger(action_self, source, game_ref, target)
        finally:
            state["_action_stack"].pop()

    Action.trigger = trigger

    def queue_action(action: Any, source: Any = None, target: Any = None) -> None:
        context = active_action_context()
        source_was_explicit = source is not None
        if source_was_explicit:
            source_card = entity_card(source)
            source_origin = "explicit"
        elif (context.get("source") or {}).get("card_id"):
            source_card = context["source"]
            source_origin = "parent"
        else:
            source_card = entity_card(None)
            source_origin = "unknown"
        setattr(action, "_inspection_source_was_explicit", source_was_explicit)
        setattr(action, "_inspection_source_card", source_card)
        setattr(action, "_inspection_source_origin", source_origin)
        if action.__class__.__name__ == "Buff":
            target_entity = getattr(action, "target", None)
            row = {
                "turn": int(game.turn),
                "seat": seat_for_player(game, getattr(target_entity, "controller", None)),
                "source": source_card,
                "source_was_explicit": source_was_explicit,
                "source_origin": source_origin,
                "target": entity_card(target_entity),
                "atk": int(getattr(action, "atk", 0) or 0),
                "health": int(getattr(action, "health", 0) or 0),
                "temporary": bool(getattr(action, "temporary", False)),
            }
            append_limited("queued_buffs", row, "truncated_actions")
        return original_queue_action(action, source=source, target=target)

    game.queue_action = queue_action

    def wrap_method(name: str, formatter):
        original = getattr(game, name)

        def wrapped(*args: Any, **kwargs: Any):
            row = formatter(*args, **kwargs)
            row["turn"] = int(game.turn)
            row["kind"] = name
            append_limited("actions", row, "truncated_actions")
            return original(*args, **kwargs)

        setattr(game, name, wrapped)

    def player_card_formatter(player: Any, card: Any = None, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return {
            "seat": seat_for_player(game, player),
            "card": entity_card(card),
        }

    wrap_method("buy_minion", player_card_formatter)
    wrap_method("play_minion", player_card_formatter)
    wrap_method("sell_minion", player_card_formatter)
    wrap_method("buy_spell", player_card_formatter)
    wrap_method("play_spell", player_card_formatter)
    wrap_method("refresh_tavern", lambda player, *args, **kwargs: {"seat": seat_for_player(game, player)})

    def buy_trinket_formatter(player: Any, offer_index: int, *args: Any, **kwargs: Any) -> dict[str, Any]:
        offers = getattr(player, "_pending_trinket_offers", []) or []
        trinket = offers[offer_index] if 0 <= offer_index < len(offers) else None
        return {
            "seat": seat_for_player(game, player),
            "offer_index": offer_index,
            "card": entity_card(trinket),
        }

    wrap_method("buy_trinket", buy_trinket_formatter)
    return state


def summarize_buff_events(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_turn: dict[str, dict[str, Any]] = defaultdict(
        lambda: {
            "total": 0,
            "attack_events": 0,
            "spacefarer_health_events": 0,
            "attack_by_target": Counter(),
            "health_by_target": Counter(),
        }
    )
    for event in events:
        key = str(event["turn"])
        row = by_turn[key]
        row["total"] += 1
        name = event["target"]["name"]
        atk = int(event.get("atk", 0) or 0)
        health = int(event.get("health", 0) or 0)
        if atk > 0:
            row["attack_events"] += 1
            row["attack_by_target"][name] += atk
        if event["target"]["card_id"] in ("BG31_820", "BG31_820_G") and health > 0:
            row["spacefarer_health_events"] += 1
            row["health_by_target"][name] += health

    out = {}
    for turn, row in sorted(by_turn.items(), key=lambda item: int(item[0])):
        out[turn] = {
            "total": row["total"],
            "attack_events": row["attack_events"],
            "spacefarer_health_events": row["spacefarer_health_events"],
            "top_attack_targets": row["attack_by_target"].most_common(8),
            "top_health_targets": row["health_by_target"].most_common(8),
        }
    return out


def _source_key(event: dict[str, Any]) -> tuple[str, str, str, str]:
    source = event.get("source") or {}
    return (
        str(source.get("card_id") or ""),
        str(source.get("name") or source.get("card_id") or "unknown"),
        str(event.get("action") or ""),
        str(event.get("source_origin") or ""),
    )


def summarize_focus_buff_sources(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    for event in events:
        key = _source_key(event)
        row = grouped.setdefault(
            key,
            {
                "source_card_id": key[0],
                "source_name": key[1],
                "action": key[2],
                "source_origin": key[3],
                "count": 0,
                "attack": 0,
                "health": 0,
                "max_single_stats": 0,
                "turns": [],
            },
        )
        atk = int(event.get("atk", 0) or 0)
        health = int(event.get("health", 0) or 0)
        row["count"] += 1
        row["attack"] += atk
        row["health"] += health
        row["max_single_stats"] = max(row["max_single_stats"], abs(atk) + abs(health))
        turn = int(event.get("turn", 0) or 0)
        if turn and (not row["turns"] or row["turns"][-1] != turn):
            row["turns"].append(turn)
    rows = list(grouped.values())
    rows.sort(
        key=lambda row: (
            abs(int(row["attack"])) + abs(int(row["health"])),
            int(row["count"]),
            int(row["max_single_stats"]),
        ),
        reverse=True,
    )
    return rows


def render_html(report: dict[str, Any]) -> str:
    focus = report.get("focus") or {}
    turns = report.get("focus_turns") or []
    command = report.get("replay_command") or ""
    rows = []
    for row in turns:
        max_minion = row.get("max_minion") or {}
        sf = row.get("spacefarers") or []
        sf_text = ", ".join(
            f"{m['atk']}/{m['health']} pos {m['position']}" for m in sf
        )
        rows.append(
            "<tr>"
            f"<td>{html.escape(str(row.get('completed_turn')))}</td>"
            f"<td>{html.escape(str(row.get('health')))}</td>"
            f"<td>{html.escape(str(row.get('tier')))}</td>"
            f"<td>{html.escape(str(row.get('board_size')))}</td>"
            f"<td>{html.escape(max_minion.get('name', ''))}</td>"
            f"<td>{html.escape(str(max_minion.get('atk', '')))}</td>"
            f"<td>{html.escape(str(max_minion.get('health', '')))}</td>"
            f"<td>{html.escape(sf_text)}</td>"
            "</tr>"
        )
    buff_rows = []
    for turn, summary in (report.get("buff_summary") or {}).items():
        buff_rows.append(
            "<tr>"
            f"<td>{html.escape(turn)}</td>"
            f"<td>{summary['total']}</td>"
            f"<td>{summary['attack_events']}</td>"
            f"<td>{summary['spacefarer_health_events']}</td>"
            f"<td>{html.escape(str(summary['top_attack_targets']))}</td>"
            f"<td>{html.escape(str(summary['top_health_targets']))}</td>"
            "</tr>"
        )
    largest_rows = []
    for row in report.get("largest_final_minions", [])[:20]:
        largest_rows.append(
            "<tr>"
            f"<td>{row['seat']}</td>"
            f"<td>{html.escape(row['hero_id'])}</td>"
            f"<td>{html.escape(row['name'])}</td>"
            f"<td>{row['atk']}</td>"
            f"<td>{row['health']}</td>"
            f"<td>{row['stats']}</td>"
            f"<td>{html.escape(str(row['buffs']))}</td>"
            "</tr>"
        )
    final_board_rows = []
    final_players = report.get("final_boards") or (
        report["snapshots"][-1]["players"] if report.get("snapshots") else []
    )
    for player in final_players:
        placement = player.get("placement")
        if placement is None:
            placement = report.get("placements", {}).get(str(player["seat"]))
        for minion in player.get("board", []):
            buffs = minion.get("buffs", {})
            final_board_rows.append(
                "<tr>"
                f"<td>{player['seat']}</td>"
                f"<td>{html.escape(str(placement))}</td>"
                f"<td>{html.escape(player.get('hero_id', ''))}</td>"
                f"<td>{minion.get('position')}</td>"
                f"<td>{html.escape(minion.get('name', ''))}</td>"
                f"<td>{minion.get('atk')}</td>"
                f"<td>{minion.get('health')}</td>"
                f"<td>{minion.get('stats')}</td>"
                f"<td>{html.escape(str(minion.get('race') or ''))}</td>"
                f"<td>{buffs.get('permanent_count', 0)}</td>"
                f"<td>{buffs.get('permanent_atk', 0)}/{buffs.get('permanent_health', 0)}</td>"
                "</tr>"
            )
    if not final_board_rows:
        final_board_rows = ['<tr><td colspan="11">No final board minions.</td></tr>']

    focus_source_rows = []
    for row in report.get("focus_buff_source_summary", [])[:50]:
        focus_source_rows.append(
            "<tr>"
            f"<td>{html.escape(str(row.get('source_name') or 'unknown'))}</td>"
            f"<td>{html.escape(str(row.get('source_card_id') or ''))}</td>"
            f"<td>{html.escape(str(row.get('action') or ''))}</td>"
            f"<td>{html.escape(str(row.get('source_origin') or ''))}</td>"
            f"<td>{row.get('count', 0)}</td>"
            f"<td>{row.get('attack', 0)}</td>"
            f"<td>{row.get('health', 0)}</td>"
            f"<td>{html.escape(str(row.get('turns') or []))}</td>"
            "</tr>"
        )
    if not focus_source_rows:
        focus_source_rows = ['<tr><td colspan="8">No focused buff source rows recorded.</td></tr>']

    focus_buff_rows = []
    for row in report.get("focus_buff_events", [])[:300]:
        after = row.get("target_stats_after", {})
        source = row.get("source") or {}
        source_name = source.get("name") or source.get("card_id") or "unknown"
        focus_buff_rows.append(
            "<tr>"
            f"<td>{row.get('turn')}</td>"
            f"<td>{html.escape(str(row.get('seat')))}</td>"
            f"<td>{html.escape(str(source_name))}</td>"
            f"<td>{html.escape(str(source.get('card_id') or ''))}</td>"
            f"<td>{html.escape(str(row.get('action') or ''))}</td>"
            f"<td>{html.escape(str((row.get('target') or {}).get('name') or ''))}</td>"
            f"<td>{row.get('atk')}</td>"
            f"<td>{row.get('health')}</td>"
            f"<td>{after.get('atk', '')}/{after.get('health', '')}</td>"
            "</tr>"
        )
    if not focus_buff_rows:
        focus_buff_rows = ['<tr><td colspan="9">No focused buff events recorded.</td></tr>']

    action_rows = []
    for row in report.get("actions", [])[:300]:
        action_rows.append(
            "<tr>"
            f"<td>{row.get('turn')}</td>"
            f"<td>{html.escape(str(row.get('seat')))}</td>"
            f"<td>{html.escape(str(row.get('kind')))}</td>"
            f"<td>{html.escape(str((row.get('card') or {}).get('name') or ''))}</td>"
            "</tr>"
        )
    if not action_rows:
        action_rows = ['<tr><td colspan="4">No wrapped game actions recorded.</td></tr>']

    event_rows = []
    for row in report.get("events", [])[:300]:
        detail = row.get("amount", "")
        if row.get("card"):
            detail = (row.get("card") or {}).get("name", "")
        event_rows.append(
            "<tr>"
            f"<td>{row.get('turn')}</td>"
            f"<td>{html.escape(str(row.get('seat')))}</td>"
            f"<td>{html.escape(str(row.get('event')))}</td>"
            f"<td>{html.escape(str(detail))}</td>"
            "</tr>"
        )
    if not event_rows:
        event_rows = ['<tr><td colspan="4">No economy/spell events recorded.</td></tr>']

    biggest_buffs = sorted(
        report.get("buff_events", []),
        key=lambda row: abs(int(row.get("atk", 0) or 0)) + abs(int(row.get("health", 0) or 0)),
        reverse=True,
    )
    big_buff_rows = []
    for row in biggest_buffs[:100]:
        after = row.get("target_stats_after", {})
        source = row.get("source") or {}
        source_name = source.get("name") or source.get("card_id") or ""
        source_origin = row.get("source_origin") or ""
        if source_origin and source_name:
            source_name = f"{source_name} ({source_origin})"
        big_buff_rows.append(
            "<tr>"
            f"<td>{row.get('turn')}</td>"
            f"<td>{html.escape(str(row.get('seat')))}</td>"
            f"<td>{html.escape(str(row.get('action') or ''))}</td>"
            f"<td>{html.escape(str(source_name))}</td>"
            f"<td>{html.escape(str((row.get('target') or {}).get('name') or ''))}</td>"
            f"<td>{row.get('atk')}</td>"
            f"<td>{row.get('health')}</td>"
            f"<td>{after.get('atk', '')}/{after.get('health', '')}</td>"
            "</tr>"
        )
    if not big_buff_rows:
        big_buff_rows = ['<tr><td colspan="8">No buff events recorded.</td></tr>']
    return f"""<!doctype html>
<html>
<head>
  <meta charset="utf-8">
  <title>Game Inspection {report['seed']} / {report['mirror_index']}</title>
  <style>
    body {{ font-family: Arial, sans-serif; margin: 24px; color: #17202a; }}
    table {{ border-collapse: collapse; width: 100%; margin: 16px 0 28px; }}
    th, td {{ border: 1px solid #d7dde5; padding: 6px 8px; font-size: 13px; vertical-align: top; }}
    th {{ background: #f4f6f8; text-align: left; }}
    code {{ background: #f4f6f8; padding: 2px 4px; }}
  </style>
</head>
<body>
  <h1>Game Inspection</h1>
  <p>Seed <code>{report['seed']}</code>, mirror <code>{report['mirror_index']}</code>,
  focus seat <code>{focus.get('seat')}</code>, hero <code>{html.escape(str(focus.get('hero_id')))}</code>.</p>
  <p>Winner by replay placements: <code>{html.escape(str(report.get('winner')))}</code>.</p>
  <p>Replay command: <code>{html.escape(command)}</code></p>
  <h2>Focus Player By Turn</h2>
  <table>
    <tr><th>Turn</th><th>Health</th><th>Tier</th><th>Board</th><th>Max Minion</th><th>Atk</th><th>Health</th><th>Spacefarer</th></tr>
    {''.join(rows)}
  </table>
  <h2>Buff Events By Turn</h2>
  <table>
    <tr><th>Turn</th><th>Total BUFF</th><th>Attack BUFF</th><th>Spacefarer Health Triggers</th><th>Top Attack Targets</th><th>Top Spacefarer Health</th></tr>
    {''.join(buff_rows)}
  </table>
  <h2>Largest Final Minions</h2>
  <table>
    <tr><th>Seat</th><th>Hero</th><th>Minion</th><th>Atk</th><th>Health</th><th>Stats</th><th>Buffs</th></tr>
    {''.join(largest_rows)}
  </table>
  <h2>Final Boards</h2>
  <table>
    <tr><th>Seat</th><th>Place</th><th>Hero</th><th>Pos</th><th>Minion</th><th>Atk</th><th>Health</th><th>Total</th><th>Race</th><th>Buffs</th><th>Permanent Stats</th></tr>
    {''.join(final_board_rows)}
  </table>
  <h2>Focused Buff Sources</h2>
  <p>Focused card: <code>{html.escape(str(report.get('focus_card_id') or 'auto'))}</code>.</p>
  <table>
    <tr><th>Source</th><th>Source ID</th><th>Action</th><th>Origin</th><th>Count</th><th>Total Atk</th><th>Total Health</th><th>Turns</th></tr>
    {''.join(focus_source_rows)}
  </table>
  <h2>Focused Buff Timeline</h2>
  <table>
    <tr><th>Turn</th><th>Seat</th><th>Source</th><th>Source ID</th><th>Action</th><th>Target</th><th>Atk</th><th>Health</th><th>Target After</th></tr>
    {''.join(focus_buff_rows)}
  </table>
  <h2>Largest Buff Events</h2>
  <table>
    <tr><th>Turn</th><th>Seat</th><th>Action</th><th>Source</th><th>Target</th><th>Atk</th><th>Health</th><th>Target After</th></tr>
    {''.join(big_buff_rows)}
  </table>
  <h2>Recorded Actions</h2>
  <table>
    <tr><th>Turn</th><th>Seat</th><th>Action</th><th>Card</th></tr>
    {''.join(action_rows)}
  </table>
  <h2>Economy And Spell Events</h2>
  <table>
    <tr><th>Turn</th><th>Seat</th><th>Event</th><th>Detail</th></tr>
    {''.join(event_rows)}
  </table>
  <p>Truncated event rows: <code>{report.get('truncated_events', 0)}</code>. Truncated action rows: <code>{report.get('truncated_actions', 0)}</code>.</p>
</body>
</html>"""


def write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")


def resolve_repo_path(path: Path) -> Path:
    if path.is_absolute():
        return path
    cwd_path = Path.cwd() / path
    if cwd_path.exists():
        return cwd_path
    return ROOT / path


def benchmark_config_for_seed(summary_path: Path, seed: int) -> tuple[dict[str, Any], Path]:
    path = resolve_repo_path(summary_path)
    summary = json.loads(path.read_text(encoding="utf-8"))
    config = dict(summary.get("config") or {})
    input_summaries = config.get("input_summaries") or []
    if config.get("hero_selection") == "merged" and input_summaries:
        for child in input_summaries:
            child_path = resolve_repo_path(Path(child))
            if not child_path.exists():
                continue
            child_summary = json.loads(child_path.read_text(encoding="utf-8"))
            child_config = dict(child_summary.get("config") or {})
            start = int(child_config.get("seed_start", seed))
            end = int(child_config.get("seed_end_exclusive", seed + 1))
            if start <= seed < end:
                return child_config, child_path
    return config, path


def apply_summary_defaults(args: argparse.Namespace) -> None:
    if not args.summary:
        return
    config, source_path = benchmark_config_for_seed(args.summary, args.seed)
    args.summary_config_source = source_path
    args.replay_mode = "benchmark"
    if args.max_turns is None and config.get("max_turns") is not None:
        args.max_turns = int(config["max_turns"])
    if args.hero_selection is None and config.get("hero_selection") in {"fixed", "rotate", "sample"}:
        args.hero_selection = str(config["hero_selection"])
    if args.hero_ids is None and config.get("hero_ids"):
        args.hero_ids = [str(card_id) for card_id in config["hero_ids"]]
    if args.hero_pool_file is None and config.get("hero_pool_file"):
        args.hero_pool_file = resolve_repo_path(Path(config["hero_pool_file"]))
    if not args.real_only and config.get("real_only"):
        args.real_only = True
    if not args.apply_anomaly and config.get("apply_anomaly"):
        args.apply_anomaly = True
    if args.policy is None and config.get("policy"):
        args.policy = str(config["policy"])
    if args.policy_weights is None and config.get("policy_weights_file"):
        args.policy_weights = resolve_repo_path(Path(config["policy_weights_file"]))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Replay one policy A/B game with detailed snapshots.")
    parser.add_argument("--seed", type=int, required=True)
    parser.add_argument(
        "--summary",
        type=Path,
        default=None,
        help="Benchmark summary.json to replay with matching shard config.",
    )
    parser.add_argument("--replay-mode", choices=["policy-ab", "benchmark"], default="policy-ab")
    parser.add_argument("--seed-start", type=int, default=None)
    parser.add_argument("--game-index", type=int, default=None)
    parser.add_argument("--mirror-index", type=int, default=0)
    parser.add_argument("--policy-a", choices=["strategic", "smart"], default="strategic")
    parser.add_argument("--policy-b", choices=["strategic", "smart"], default="smart")
    parser.add_argument("--label-a", default=None)
    parser.add_argument("--label-b", default=None)
    parser.add_argument("--weights-a", type=Path, default=None)
    parser.add_argument("--weights-b", type=Path, default=None)
    parser.add_argument("--policy", choices=["strategic", "smart", "greedy", "undead-focus"], default=None)
    parser.add_argument("--policy-weights", type=Path, default=None)
    parser.add_argument("--hero-selection", choices=["fixed", "rotate", "sample"], default=None)
    parser.add_argument("--hero-ids", nargs=8, default=None)
    parser.add_argument("--hero-pool-file", type=Path, default=None)
    parser.add_argument("--real-only", action="store_true")
    parser.add_argument("--max-turns", type=int, default=None)
    parser.add_argument("--apply-anomaly", action="store_true")
    parser.add_argument("--focus-seat", type=int, default=None)
    parser.add_argument("--focus-hero-id", default=None)
    parser.add_argument("--focus-card-id", default=None)
    parser.add_argument("--event-limit", type=int, default=50000)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    apply_summary_defaults(args)
    if args.max_turns is None:
        args.max_turns = 50 if args.replay_mode == "benchmark" else 20
    if args.replay_mode == "benchmark":
        args.hero_selection = args.hero_selection or "fixed"
        args.policy = args.policy or "strategic"
    return args


def choose_focus(report: dict[str, Any], args: argparse.Namespace) -> int | None:
    if args.focus_seat is not None:
        return args.focus_seat
    final_players = report["snapshots"][-1]["players"] if report["snapshots"] else []
    if args.focus_hero_id:
        for player in final_players:
            if player["hero_id"] == args.focus_hero_id:
                return player["seat"]
    if args.focus_card_id:
        for player in final_players:
            for minion in player["board"]:
                if minion["card_id"] == args.focus_card_id:
                    return player["seat"]
    return None


def run_inspection(args: argparse.Namespace) -> dict[str, Any]:
    import_card_registries()
    game_index = args.game_index
    if game_index is None:
        if args.seed_start is None:
            game_index = args.seed
        else:
            game_index = args.seed - args.seed_start
    configs = []
    if args.replay_mode == "benchmark":
        fixed_hero_ids = list(args.hero_ids or DEFAULT_HERO_IDS)
        hero_pool = load_benchmark_hero_pool(args.hero_pool_file, real_only=args.real_only)
        hero_ids = select_benchmark_hero_ids(
            args.seed,
            args.hero_selection,
            fixed_hero_ids,
            hero_pool,
        )
        game = Game.create_game(
            hero_ids=hero_ids,
            seed=args.seed,
            apply_anomaly=args.apply_anomaly,
        )
        game.recruit_policy_name = args.policy
        policy_weights = load_benchmark_policy_weights(args.policy_weights)
        if args.policy == "strategic" and policy_weights:
            from hsrl.agents.strategic_policy import StrategicRecruitPolicy

            game._strategic_recruit_policy = StrategicRecruitPolicy(policy_weights)
        elif args.policy == "smart":
            from hsrl.agents.smart_strategic_policy import SmartStrategicPolicy

            game._strategic_recruit_policy = SmartStrategicPolicy(policy_weights or {})
        elif args.policy == "undead-focus":
            from hsrl.agents.undead_focus_policy import UndeadFocusPolicy

            game._strategic_recruit_policy = UndeadFocusPolicy(policy_weights or {})
        assigned_configs = [args.policy for _player in game.players]
        ranker = benchmark_rank_players
    else:
        hero_pool = load_real_hero_pool()
        configs = [
            PolicyConfig(
                args.label_a or args.policy_a,
                args.policy_a,
                load_weights(args.weights_a),
                str(args.weights_a) if args.weights_a else None,
            ),
            PolicyConfig(
                args.label_b or args.policy_b,
                args.policy_b,
                load_weights(args.weights_b),
                str(args.weights_b) if args.weights_b else None,
            ),
        ]
        hero_ids = sample_hero_ids(hero_pool, args.seed)
        game = Game.create_game(hero_ids=hero_ids, seed=args.seed, apply_anomaly=args.apply_anomaly)
        assigned_configs = [
            assignment_for_seat(seat, game_index, args.mirror_index, configs)
            for seat in range(len(game.players))
        ]
        for player, config in zip(game.players, assigned_configs):
            player.recruit_policy = build_policy(config)
        ranker = rank_players

    instrumentation = install_instrumentation(game, args.event_limit)
    snapshots = [snapshot(game, "start")]
    started = time.perf_counter()
    while game.state == State.RUNNING:
        current_turn = int(game.turn)
        if current_turn > args.max_turns:
            break
        game.run_turn()
        snapshots.append(snapshot(game, "after_turn", completed_turn=current_turn))
        alive = game._not_eliminated_players()
        if len(alive) == 1:
            game.state = State.COMPLETE
            alive[0].set_tag(GameTag.PLAYSTATE, PlayState.WON)
            break
        if len(alive) == 0:
            game.state = State.COMPLETE
            break
        if game.turn >= args.max_turns:
            game.state = State.COMPLETE
            break

    placements = {
        player_index: place
        for place, (player_index, _player) in enumerate(ranker(game), start=1)
    }
    final_snapshot = snapshots[-1]
    final_boards = []
    largest = []
    for player in final_snapshot["players"]:
        final_boards.append(
            {
                "seat": player["seat"],
                "hero_id": player["hero_id"],
                "hero_name": player.get("hero_name"),
                "placement": placements.get(player["seat"] - 1),
                "alive": player.get("alive"),
                "health": player.get("health"),
                "armor": player.get("armor"),
                "tier": player.get("tier"),
                "board_size": player.get("board_size"),
                "board": player.get("board", []),
                "trinkets": player.get("trinkets", []),
                "listener_counts": player.get("listener_counts", {}),
            }
        )
        for minion in player["board"]:
            largest.append(
                {
                    **minion,
                    "seat": player["seat"],
                    "hero_id": player["hero_id"],
                    "placement": placements.get(player["seat"] - 1),
                }
            )
    largest.sort(key=lambda row: row["stats"], reverse=True)

    report = {
        "schema_version": 2,
        "kind": "policy_game_inspection",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "replay_mode": args.replay_mode,
        "summary_config_source": str(getattr(args, "summary_config_source", "")),
        "seed": args.seed,
        "seed_start": args.seed_start,
        "game_index": game_index,
        "mirror_index": args.mirror_index,
        "max_turns": args.max_turns,
        "seconds": time.perf_counter() - started,
        "hero_ids": hero_ids,
        "assignments": [
            config.label if hasattr(config, "label") else str(config)
            for config in assigned_configs
        ],
        "replay_command": " ".join(str(part) for part in sys.argv),
        "placements": {str(index + 1): place for index, place in placements.items()},
        "winner": min(placements.items(), key=lambda item: item[1])[0] + 1 if placements else None,
        "snapshots": snapshots,
        "final_boards": final_boards,
        "final_board_minions": largest,
        "largest_final_minions": largest[:50],
        "buff_events": instrumentation["buff_events"],
        "events": instrumentation["events"],
        "queued_buffs": instrumentation["queued_buffs"],
        "actions": instrumentation["actions"],
        "truncated_events": instrumentation["truncated_events"],
        "truncated_actions": instrumentation["truncated_actions"],
    }
    focus_seat = choose_focus(report, args)
    report["focus"] = None
    report["focus_turns"] = []
    if focus_seat is not None:
        report["focus"] = next(
            (p for p in final_snapshot["players"] if p["seat"] == focus_seat),
            {"seat": focus_seat},
        )
        for snap in snapshots:
            player = next((p for p in snap["players"] if p["seat"] == focus_seat), None)
            if player is not None:
                report["focus_turns"].append(
                    {
                        "completed_turn": snap.get("completed_turn"),
                        "game_turn": snap["game_turn"],
                        **player,
                    }
                )
    focus_events = [
        event for event in report["buff_events"]
        if focus_seat is None or event.get("seat") == focus_seat
    ]
    report["buff_summary"] = summarize_buff_events(focus_events)
    focus_card_id = args.focus_card_id
    if focus_card_id is None and report.get("focus"):
        max_minion = (report["focus"] or {}).get("max_minion") or {}
        focus_card_id = max_minion.get("card_id")
    focus_buff_events = focus_events
    if focus_card_id:
        focus_buff_events = [
            event for event in focus_events
            if (event.get("target") or {}).get("card_id") == focus_card_id
        ]
    report["focus_card_id"] = focus_card_id
    report["focus_buff_events"] = focus_buff_events
    report["focus_buff_source_summary"] = summarize_focus_buff_sources(focus_buff_events)
    return report


def main() -> int:
    args = parse_args()
    report = run_inspection(args)
    write_json(args.out_dir / "inspection.json", report)
    (args.out_dir / "index.html").write_text(render_html(report), encoding="utf-8")
    print(f"inspection={args.out_dir / 'inspection.json'}")
    print(f"report={args.out_dir / 'index.html'}")
    focus = report.get("focus") or {}
    print(f"focus_seat={focus.get('seat')}")
    if report["largest_final_minions"]:
        top = report["largest_final_minions"][0]
        print(f"largest={top['name']} {top['atk']}/{top['health']} seat={top['seat']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
