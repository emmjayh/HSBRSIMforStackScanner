"""
HSRL Game Engine

Manages the full Battlegrounds game state and turn flow.

Phases:
  Recruit Phase -> Combat Phase -> Recruit Phase -> ...

Combat rules:
  - Player with more minions attacks first; tie -> random
  - Minions attack left-to-right, alternating sides
  - All targets random (with Taunt priority)
  - Damage cap applies until top 4
"""

from __future__ import annotations

import copy
import random
from collections import namedtuple
from typing import Any, Dict, List, Optional, Tuple, TYPE_CHECKING

# ── Combat Memory ──────────────────────────────────────────────────────────
# Per-opponent record of last combat encounter. Persists across turns so
# the POMDP value network can use HDT-observable "last known board" info.

CombatRecord = namedtuple("CombatRecord", [
    "board",         # List[Minion] — snapshot of opponent's board
    "turn",          # int — game turn when combat occurred
    "damage_dealt",  # int — damage dealt TO this opponent
    "damage_taken",  # int — damage taken FROM this opponent
    "result",        # float — 1.0=win, 0.0=loss, 0.5=draw
])

from hsrl.core.enums import CardType, GameTag, PlayState, Race, State, Step, Zone
from hsrl.core.entity import CardData
from hsrl.core.events import *
from hsrl.core.minion import Minion
from hsrl.core.player import Player
from hsrl.core.secret import SecretTriggerResult

from hsrl.core.actions import MAX_HAND_SIZE, GainGold, Action

if TYPE_CHECKING:
    from hsrl.core.actions import Action


class Game:
    """
    Main game controller for a Battlegrounds match.
    """

    def __init__(self, players: List[Player], card_db=None, seed: int = None):
        self.players = players
        self.card_db = card_db
        self.turn: int = 0
        # Per-game random state — set seed for deterministic replay.
        self.rng = random.Random(seed) if seed is not None else random.Random()
        self._seed = seed
        self.step: Step = Step.INVALID
        self.state: State = State.INVALID
        # Combat event log for audit/demo
        self._combat_event_log: List[dict] = []
        self._action_queue: List[Tuple[Action, BaseEntity, Optional[BaseEntity]]] = []
        self._event_listeners: List[Tuple[BaseEntity, EventListener]] = []
        self._next_entity_id = 1
        self._last_attack_target: Optional["Minion"] = None
        self._last_defender: Optional[Player] = None  # Last defender in combat (for tiebreaker)
        self._deferred_actions: List[Tuple[Player, Action]] = []
        self._turn_schedule: dict = {}   # turn → list of callbacks
        self._combat_death_log: List[Minion] = []
        self._combat_summon_log: List[Minion] = []
        self.in_combat: bool = False
        self.active_player: Optional[Player] = None  # Current active player during recruit
        self.minion_pool = None  # Lazy init via init_pool()
        self.spell_pool = None   # Lazy init via init_pool()
        self.active_anomaly = None  # Optional Anomaly entity (game-wide modifier)
        self.active_tribes: Optional[set] = None  # Set of playable tribes (None = all, unset)
        self._combat_pairs: List[Tuple[Player, Player]] = []  # (player, opponent) per combat
        self._current_combat_opponents: Dict[Player, Player] = {}
        self._current_ghost_combat_boards: Dict[Any, List[Minion]] = {}
        self._pending_targeted_queue: list = []  # TargetedActions awaiting target selection
        self._pending_choice = None  # Optional PendingChoice — discover/choose awaiting resolution
        self._auto_resolve_choices: bool = True  # Auto-resolve pending choices in heuristic/test mode
        self._queue_truncations: int = 0
        self._last_queue_truncation: Optional[dict] = None
        self._simultaneous_depth: int = 0
        self._pending_venomous_hits: list = []
        self.recruit_policy_name: str = "strategic"
        self._strategic_recruit_policy = None

        # Combat memory: per-player per-opponent last-seen board snapshots.
        # combat_memory[player_id][opponent_id] = CombatRecord
        self.combat_memory: Dict[int, Dict[int, CombatRecord]] = {}

        # Per-player triple tracking: triples_by_tier[player_id] = {tier: count}
        self._triples_by_tier: Dict[int, Dict[int, int]] = {}

        # Per-player tavern upgrade timing: upgrade_turns[player_id] = {tier: turn}
        self._tavern_upgrade_turns: Dict[int, Dict[int, int]] = {}

        # Player elimination ordering for authoritative placement summaries.
        self._death_counter: int = 0

        for p in self.players:
            p.game = self

    # ── Deep state snapshot / restore for MCTS search ──────────────────────

    def snapshot_player_state(self, player: Player) -> dict:
        """Deep snapshot of a player's mutable state for safe search restore.

        Snaps the player's board, hand, tavern and all their entities' tags,
        buffs, and script overrides. This allows MCTS to mutate entity state
        during forward simulation and then perfectly restore.

        Returns a dict that can be passed to restore_player_state().
        """
        def _snap_entity(e) -> dict:
            return e.snapshot()  # BaseEntity.snapshot()

        def _snap_list(lst: list) -> list:
            return [(_snap_entity(e), e, getattr(e, "controller", None)) for e in lst]

        def _snap_entity_refs(lst: list) -> list:
            return [(_snap_entity(e), e, getattr(e, "controller", None)) for e in lst]

        def _snap_optional_entity(entity):
            if entity is None:
                return None
            return (_snap_entity(entity), entity, getattr(entity, "controller", None))

        def _rng_state(rng):
            if rng is None or not hasattr(rng, "getstate"):
                return None
            try:
                return rng.getstate()
            except TypeError:
                return None

        def _pool_state(pool, include_active: bool = False):
            if pool is None:
                return None
            state = {
                "pools": copy.deepcopy(getattr(pool, "_pools", None)),
                "rng_state": _rng_state(getattr(pool, "rng", None)),
            }
            if include_active:
                state["active"] = copy.deepcopy(getattr(pool, "_active", None))
            return state

        def _snap_runtime_value(value):
            if isinstance(value, dict):
                return {
                    _snap_runtime_value(key): _snap_runtime_value(val)
                    for key, val in value.items()
                }
            if isinstance(value, list):
                return [_snap_runtime_value(item) for item in value]
            if isinstance(value, tuple):
                return tuple(_snap_runtime_value(item) for item in value)
            if isinstance(value, set):
                return {_snap_runtime_value(item) for item in value}
            return value

        def _snap_action(action):
            if not hasattr(action, "trigger") or not hasattr(action, "__dict__"):
                return action
            return (
                action,
                {
                    "attrs": {
                        name: _snap_runtime_value(value)
                        for name, value in action.__dict__.items()
                    },
                },
            )

        def _snap_action_queue(queue: list) -> list:
            return [
                (_snap_action(action), source, target)
                for action, source, target in queue
            ]

        def _snap_deferred_actions(queue: list) -> list:
            return [
                (queued_player, _snap_action(action))
                for queued_player, action in queue
            ]

        def _snap_pending_targeted_queue(queue: list) -> list:
            return [_snap_action(action) for action in queue]

        def _snap_event_listener(listener):
            if not hasattr(listener, "__dict__"):
                return listener
            attrs = {}
            for name, value in listener.__dict__.items():
                if name == "action":
                    attrs[name] = _snap_action(value)
                else:
                    attrs[name] = _snap_runtime_value(value)
            return (listener, attrs)

        def _snap_event_listeners(listeners: list) -> list:
            return [
                (entity, _snap_event_listener(listener))
                for entity, listener in listeners
            ]

        def _snap_pending_choice(choice):
            if choice is None or not hasattr(choice, "__dict__"):
                return choice
            return (
                choice.__class__,
                {
                    name: _snap_runtime_value(value)
                    for name, value in choice.__dict__.items()
                },
            )

        player_runtime_attrs = (
            "_death_turn",
            "_death_order",
            "_eleventh_hour_used",
            "_tavern_min_tier",
            "_tavern_parity",
            "_power_of_the_storm_listener_registered",
            "_cookie_pot_races",
            "_maiev_card",
            "_barov_guess_id",
            "_barov_guess",
            "_match_fixing_guess_id",
            "_mystery_cube_trinket",
            "_crystal_ball_last_trinket_id",
            "_zerg_morph_listener_registered",
        )
        game_runtime_attrs = (
            "_auto_resolve_choices",
            "_combat_event_log",
            "_event_depth",
            "_event_stack",
            "_last_discovered_id",
            "_last_combat_winner",
            "_policy_trace_enabled",
            "_policy_trace_limit",
            "_policy_decision_traces",
            "_policy_trace_truncated",
        )

        def _snap_runtime_attrs(entity, attrs: tuple) -> dict:
            state = {}
            for attr in attrs:
                if not hasattr(entity, attr):
                    continue
                value = getattr(entity, attr)
                if isinstance(value, (dict, list, set, tuple)):
                    value = copy.deepcopy(value)
                state[attr] = value
            return state

        def _snap_optional_ref_list(value):
            if value is None:
                return None
            return _snap_entity_refs(value)

        def _snap_player_owned_state(p: Player) -> dict:
            has_last_opponent_board = hasattr(p, "last_opponent_board")
            has_last_combat_board = hasattr(p, "last_combat_board")
            return {
                "gold": p.gold,
                "health": p.health,
                "armor": p.armor,
                "tavern_tier": p.tavern_tier,
                "board": _snap_list(p.board),
                "hand": _snap_list(p.hand),
                "tavern": _snap_list(p.tavern),
                "graveyard": _snap_list(p.graveyard),
                "secrets": _snap_list(p.secrets),
                "start_of_combat_board": _snap_list(p._start_of_combat_board),
                "trinkets": _snap_list(p.trinkets),
                "active_quest": _snap_optional_entity(p.active_quest),
                "rewards": _snap_list(p.rewards),
                "tags": copy.deepcopy(p.tags),
                "auras": copy.deepcopy(p.auras),
                "tavern_buffs": copy.deepcopy(p.tavern_buffs),
                "pending_trinket_offers": list(p._pending_trinket_offers),
                "pending_trinket_slot": p._pending_trinket_slot,
                "has_last_opponent_board": has_last_opponent_board,
                "last_opponent_board": (
                    _snap_optional_ref_list(p.last_opponent_board)
                    if has_last_opponent_board
                    else None
                ),
                "has_last_combat_board": has_last_combat_board,
                "last_combat_board": (
                    _snap_optional_ref_list(p.last_combat_board)
                    if has_last_combat_board
                    else None
                ),
                "buddy_card_id": p._buddy_card_id,
                "buddy_meter": p._buddy_meter,
                "buddy_meter_max": p._buddy_meter_max,
                "buddy_cost": p._buddy_cost,
                "buddy_obtained": p._buddy_obtained,
                "buddy_golden_available": p._buddy_golden_available,
                "until_next_turn_restore_values": copy.deepcopy(
                    p._until_next_turn_restore_values,
                ),
                "runtime_attrs": _snap_runtime_attrs(p, player_runtime_attrs),
            }

        import copy
        player_state = _snap_player_owned_state(player)

        return {
            **player_state,
            "other_players": [
                (p, _snap_player_owned_state(p))
                for p in self.players
                if p is not player
            ],
            "action_queue": _snap_action_queue(self._action_queue),
            "deferred_actions": _snap_deferred_actions(self._deferred_actions),
            "turn_schedule": {
                turn: list(callbacks)
                for turn, callbacks in self._turn_schedule.items()
            },
            "pending_targeted_queue": _snap_pending_targeted_queue(
                self._pending_targeted_queue,
            ),
            "event_listeners": _snap_event_listeners(self._event_listeners),
            "pending_choice": _snap_pending_choice(self._pending_choice),
            "simultaneous_depth": self._simultaneous_depth,
            "pending_venomous_hits": list(self._pending_venomous_hits),
            "combat_death_log": _snap_entity_refs(self._combat_death_log),
            "combat_summon_log": _snap_entity_refs(self._combat_summon_log),
            "next_entity_id": self._next_entity_id,
            "turn": self.turn,
            "step": self.step,
            "state": self.state,
            "in_combat": self.in_combat,
            "active_player": self.active_player,
            "last_attack_target": self._last_attack_target,
            "last_defender": self._last_defender,
            "combat_pairs": list(self._combat_pairs),
            "current_combat_opponents": dict(self._current_combat_opponents),
            "current_ghost_combat_boards": {
                owner: _snap_entity_refs(board)
                for owner, board in self._current_ghost_combat_boards.items()
            },
            "combat_memory": copy.deepcopy(self.combat_memory),
            "triples_by_tier": copy.deepcopy(self._triples_by_tier),
            "tavern_upgrade_turns": copy.deepcopy(self._tavern_upgrade_turns),
            "death_counter": self._death_counter,
            "queue_truncations": self._queue_truncations,
            "last_queue_truncation": copy.deepcopy(self._last_queue_truncation),
            "active_tribes": copy.deepcopy(self.active_tribes),
            "active_anomaly": _snap_optional_entity(self.active_anomaly),
            "game_runtime_attrs": _snap_runtime_attrs(self, game_runtime_attrs),
            "rng_state": _rng_state(self.rng),
            "minion_pool": _pool_state(self.minion_pool),
            "spell_pool": _pool_state(self.spell_pool, include_active=True),
        }

    def restore_player_state(self, player: Player, saved: dict) -> None:
        """Restore player state from a snapshot taken by snapshot_player_state()."""
        import copy

        def _restore_list(lst: list, snaps: list) -> None:
            lst.clear()
            for item in snaps:
                if len(item) == 3:
                    snap, entity, controller = item
                else:
                    snap, entity = item
                    controller = getattr(entity, "controller", None)
                entity.restore_snapshot(snap)
                entity.controller = controller
                lst.append(entity)

        def _restore_entity_refs(snaps: list) -> list:
            restored = []
            for item in snaps:
                if len(item) == 3:
                    snap, entity, controller = item
                else:
                    snap, entity = item
                    controller = getattr(entity, "controller", None)
                entity.restore_snapshot(snap)
                entity.controller = controller
                restored.append(entity)
            return restored

        def _restore_optional_entity(item):
            if item is None:
                return None
            if len(item) == 3:
                snap, entity, controller = item
            else:
                snap, entity = item
                controller = getattr(entity, "controller", None)
            entity.restore_snapshot(snap)
            entity.controller = controller
            return entity

        def _restore_rng(rng, state) -> None:
            if rng is None or state is None or not hasattr(rng, "setstate"):
                return
            rng.setstate(state)

        def _restore_pool(pool, state, include_active: bool = False) -> None:
            if pool is None or state is None:
                return
            pools = state.get("pools")
            if pools is not None:
                pool._pools = copy.deepcopy(pools)
            if include_active and "active" in state:
                pool._active = copy.deepcopy(state["active"])
            _restore_rng(getattr(pool, "rng", None), state.get("rng_state"))

        def _snap_runtime_value(value):
            if isinstance(value, dict):
                return {
                    _snap_runtime_value(key): _snap_runtime_value(val)
                    for key, val in value.items()
                }
            if isinstance(value, list):
                return [_snap_runtime_value(item) for item in value]
            if isinstance(value, tuple):
                return tuple(_snap_runtime_value(item) for item in value)
            if isinstance(value, set):
                return {_snap_runtime_value(item) for item in value}
            return value

        def _restore_action(saved_action):
            if (
                isinstance(saved_action, tuple)
                and len(saved_action) == 2
                and isinstance(saved_action[1], dict)
                and hasattr(saved_action[0], "trigger")
            ):
                action, state = saved_action
                if "attrs" in state:
                    attrs = state["attrs"]
                    for name in list(action.__dict__):
                        if name not in attrs:
                            delattr(action, name)
                    for name, value in attrs.items():
                        setattr(action, name, _snap_runtime_value(value))
                else:
                    if hasattr(action, "_target") or "_target" in state:
                        action._target = state.get("_target")
                    if hasattr(action, "_source") or "_source" in state:
                        action._source = state.get("_source")
                return action
            return saved_action

        def _restore_action_queue(queue: list) -> list:
            return [
                (_restore_action(action), source, target)
                for action, source, target in queue
            ]

        def _restore_deferred_actions(queue: list) -> list:
            return [
                (queued_player, _restore_action(action))
                for queued_player, action in queue
            ]

        def _restore_pending_targeted_queue(queue: list) -> list:
            return [_restore_action(action) for action in queue]

        def _restore_event_listener(saved_listener):
            if (
                isinstance(saved_listener, tuple)
                and len(saved_listener) == 2
                and hasattr(saved_listener[0], "check")
                and isinstance(saved_listener[1], dict)
            ):
                listener, attrs = saved_listener
                for name in list(listener.__dict__):
                    if name not in attrs:
                        delattr(listener, name)
                for name, value in attrs.items():
                    if name == "action":
                        setattr(listener, name, _restore_action(value))
                    else:
                        setattr(listener, name, _snap_runtime_value(value))
                return listener
            return saved_listener

        def _restore_event_listeners(listeners: list) -> list:
            restored = []
            for item in listeners:
                if len(item) == 3:
                    entity, listener, saved_action = item
                    listener.action = _restore_action(saved_action)
                elif len(item) == 2:
                    entity, saved_listener = item
                    listener = _restore_event_listener(saved_listener)
                else:
                    entity, listener = item
                restored.append((entity, listener))
            return restored

        def _restore_pending_choice(saved_choice):
            if (
                isinstance(saved_choice, tuple)
                and len(saved_choice) == 2
                and isinstance(saved_choice[0], type)
                and isinstance(saved_choice[1], dict)
            ):
                cls, attrs = saved_choice
                choice = cls.__new__(cls)
                for name, value in attrs.items():
                    setattr(choice, name, _snap_runtime_value(value))
                return choice
            return saved_choice

        player_runtime_attrs = (
            "_death_turn",
            "_death_order",
            "_eleventh_hour_used",
            "_tavern_min_tier",
            "_tavern_parity",
            "_power_of_the_storm_listener_registered",
            "_cookie_pot_races",
            "_maiev_card",
            "_barov_guess_id",
            "_barov_guess",
            "_match_fixing_guess_id",
            "_mystery_cube_trinket",
            "_crystal_ball_last_trinket_id",
            "_zerg_morph_listener_registered",
        )
        game_runtime_attrs = (
            "_auto_resolve_choices",
            "_combat_event_log",
            "_event_depth",
            "_event_stack",
            "_last_discovered_id",
            "_last_combat_winner",
            "_policy_trace_enabled",
            "_policy_trace_limit",
            "_policy_decision_traces",
            "_policy_trace_truncated",
        )

        def _restore_runtime_attrs(entity, state: dict, attrs: tuple) -> None:
            saved_attrs = state.get("runtime_attrs", {})
            for attr in attrs:
                if attr in saved_attrs:
                    value = saved_attrs[attr]
                    if isinstance(value, (dict, list, set, tuple)):
                        value = copy.deepcopy(value)
                    setattr(entity, attr, value)
                elif hasattr(entity, attr):
                    delattr(entity, attr)

        def _restore_optional_ref_list(saved_refs):
            if saved_refs is None:
                return None
            return _restore_entity_refs(saved_refs)

        def _restore_player_memory_attr(
            restored_player: Player,
            state: dict,
            attr: str,
        ) -> None:
            present_key = f"has_{attr}"
            if present_key not in state:
                return
            if state[present_key]:
                setattr(
                    restored_player,
                    attr,
                    _restore_optional_ref_list(state.get(attr)),
                )
            elif hasattr(restored_player, attr):
                delattr(restored_player, attr)

        def _restore_player_owned_state(restored_player: Player, state: dict) -> None:
            if "tags" in state:
                restored_player.tags = copy.deepcopy(state["tags"])
            else:
                restored_player.gold = state["gold"]
                restored_player.health = state["health"]
                restored_player.armor = state["armor"]
                restored_player.tavern_tier = state["tavern_tier"]

            _restore_list(restored_player.board, state["board"])
            _restore_list(restored_player.hand, state["hand"])
            _restore_list(restored_player.tavern, state["tavern"])
            if "graveyard" in state:
                _restore_list(restored_player.graveyard, state["graveyard"])
            if "secrets" in state:
                _restore_list(restored_player.secrets, state["secrets"])
            if "start_of_combat_board" in state:
                _restore_list(
                    restored_player._start_of_combat_board,
                    state["start_of_combat_board"],
                )
            if "trinkets" in state:
                _restore_list(restored_player.trinkets, state["trinkets"])
            if "active_quest" in state:
                restored_player.active_quest = _restore_optional_entity(
                    state["active_quest"],
                )
            if "rewards" in state:
                _restore_list(restored_player.rewards, state["rewards"])

            restored_player.auras = copy.deepcopy(
                state.get("auras", restored_player.auras),
            )
            restored_player.tavern_buffs = copy.deepcopy(
                state.get("tavern_buffs", restored_player.tavern_buffs),
            )
            restored_player._pending_trinket_offers = list(
                state.get(
                    "pending_trinket_offers",
                    restored_player._pending_trinket_offers,
                ),
            )
            restored_player._pending_trinket_slot = state.get(
                "pending_trinket_slot",
                restored_player._pending_trinket_slot,
            )
            _restore_player_memory_attr(
                restored_player,
                state,
                "last_opponent_board",
            )
            _restore_player_memory_attr(
                restored_player,
                state,
                "last_combat_board",
            )
            restored_player._buddy_card_id = state.get(
                "buddy_card_id",
                restored_player._buddy_card_id,
            )
            restored_player._buddy_meter = state.get(
                "buddy_meter",
                restored_player._buddy_meter,
            )
            restored_player._buddy_meter_max = state.get(
                "buddy_meter_max",
                restored_player._buddy_meter_max,
            )
            restored_player._buddy_cost = state.get(
                "buddy_cost",
                restored_player._buddy_cost,
            )
            restored_player._buddy_obtained = state.get(
                "buddy_obtained",
                restored_player._buddy_obtained,
            )
            restored_player._buddy_golden_available = state.get(
                "buddy_golden_available",
                restored_player._buddy_golden_available,
            )
            restored_player._until_next_turn_restore_values = copy.deepcopy(
                state.get(
                    "until_next_turn_restore_values",
                    restored_player._until_next_turn_restore_values,
                ),
            )
            _restore_runtime_attrs(
                restored_player,
                state,
                player_runtime_attrs,
            )

        _restore_player_owned_state(player, saved)
        if "other_players" in saved:
            for other_player, other_saved in saved["other_players"]:
                _restore_player_owned_state(other_player, other_saved)

        if "action_queue" in saved:
            self._action_queue = _restore_action_queue(saved["action_queue"])
        if "deferred_actions" in saved:
            self._deferred_actions = _restore_deferred_actions(
                saved["deferred_actions"],
            )
        if "turn_schedule" in saved:
            self._turn_schedule = {
                turn: list(callbacks)
                for turn, callbacks in saved["turn_schedule"].items()
            }
        if "pending_targeted_queue" in saved:
            self._pending_targeted_queue = _restore_pending_targeted_queue(
                saved["pending_targeted_queue"],
            )
        if "event_listeners" in saved:
            self._event_listeners = _restore_event_listeners(saved["event_listeners"])
        if "pending_choice" in saved:
            self._pending_choice = _restore_pending_choice(saved["pending_choice"])
        if "simultaneous_depth" in saved:
            self._simultaneous_depth = saved["simultaneous_depth"]
        if "pending_venomous_hits" in saved:
            self._pending_venomous_hits = list(saved["pending_venomous_hits"])
        if "combat_death_log" in saved:
            self._combat_death_log = _restore_entity_refs(saved["combat_death_log"])
        if "combat_summon_log" in saved:
            self._combat_summon_log = _restore_entity_refs(saved["combat_summon_log"])
        if "next_entity_id" in saved:
            self._next_entity_id = saved["next_entity_id"]
        if "turn" in saved:
            self.turn = saved["turn"]
        if "step" in saved:
            self.step = saved["step"]
        if "state" in saved:
            self.state = saved["state"]
        if "in_combat" in saved:
            self.in_combat = saved["in_combat"]
        if "active_player" in saved:
            self.active_player = saved["active_player"]
        if "last_attack_target" in saved:
            self._last_attack_target = saved["last_attack_target"]
        if "last_defender" in saved:
            self._last_defender = saved["last_defender"]
        if "combat_pairs" in saved:
            self._combat_pairs = list(saved["combat_pairs"])
        if "current_combat_opponents" in saved:
            self._current_combat_opponents = dict(saved["current_combat_opponents"])
        if "current_ghost_combat_boards" in saved:
            self._current_ghost_combat_boards = {
                owner: _restore_entity_refs(board)
                for owner, board in saved["current_ghost_combat_boards"].items()
            }
        if "combat_memory" in saved:
            self.combat_memory = copy.deepcopy(saved["combat_memory"])
        if "triples_by_tier" in saved:
            self._triples_by_tier = copy.deepcopy(saved["triples_by_tier"])
        if "tavern_upgrade_turns" in saved:
            self._tavern_upgrade_turns = copy.deepcopy(saved["tavern_upgrade_turns"])
        if "death_counter" in saved:
            self._death_counter = saved["death_counter"]
        if "queue_truncations" in saved:
            self._queue_truncations = saved["queue_truncations"]
        if "last_queue_truncation" in saved:
            self._last_queue_truncation = copy.deepcopy(saved["last_queue_truncation"])
        if "active_tribes" in saved:
            self.active_tribes = copy.deepcopy(saved["active_tribes"])
        if "active_anomaly" in saved:
            self.active_anomaly = _restore_optional_entity(saved["active_anomaly"])
        if "game_runtime_attrs" in saved:
            _restore_runtime_attrs(
                self,
                {"runtime_attrs": saved["game_runtime_attrs"]},
                game_runtime_attrs,
            )
        _restore_rng(self.rng, saved.get("rng_state"))
        _restore_pool(self.minion_pool, saved.get("minion_pool"))
        _restore_pool(self.spell_pool, saved.get("spell_pool"), include_active=True)

    def init_pool(self) -> None:
        """Initialize the shared minion and spell pools. Call after card_db is set."""
        from hsrl.core.minion_pool import MinionPool
        from hsrl.core.spell_pool import SpellPool
        self.minion_pool = MinionPool(self.card_db, rng=self.rng)
        self.spell_pool = SpellPool(self.card_db, rng=self.rng)

    def refresh_tavern(self, player: Player, preserve_frozen: bool = False) -> None:
        """Refresh Bob's tavern offerings for a player.

        Args:
            preserve_frozen: If True, minions with FROZEN tag persist and gain
                +2/+1. Only True during automatic turn-start refresh.
                Manual refreshes (hero powers, spells) set this to False.
        """
        if self.minion_pool is None:
            return
        # Consume free refresh if available
        free_remaining = player.get_tag(GameTag.FREE_REFRESH_REMAINING, 0)
        if free_remaining > 0:
            player.set_tag(GameTag.FREE_REFRESH_REMAINING, free_remaining - 1)
        tavern_tier = player.tavern_tier
        # Anomaly: always 7 cards in tavern
        anomaly_always7 = (
            self.active_anomaly is not None
            and not isinstance(self.active_anomaly, bool)
            and getattr(self.active_anomaly, '_tavern_always_7', False)
        )
        player_always7 = player.get_tag(GameTag.ALWAYS_7_TAVERN_CARDS, False)
        # Anomaly: tier filter (only specific tiers)
        anomaly_allowed_tiers = None
        if (self.active_anomaly is not None
                and not isinstance(self.active_anomaly, bool)):
            anomaly_allowed_tiers = getattr(self.active_anomaly, '_allowed_tiers', None)
        # Preserve frozen minions only during auto-refresh
        frozen_minions = []
        if preserve_frozen:
            for m in player.tavern:
                if m.get_tag(GameTag.FROZEN, False):
                    from hsrl.core.actions import BuffEnchantment
                    m.add_buff(BuffEnchantment(atk=2, health=1))
                    m.set_tag(GameTag.HEALTH, m.max_health)
                    frozen_minions.append(m)
        # Offer counts include frozen minions (subtract from new draws)
        offer_counts = {1: 3, 2: 4, 3: 4, 4: 5, 5: 5, 6: 6}
        base_count = offer_counts.get(tavern_tier, 6)
        always7 = anomaly_always7 or player_always7
        spell_slot_reserved = (
            1 if always7 and self.spell_pool is not None and len(frozen_minions) < 7 else 0
        )
        count = max(0, base_count - len(frozen_minions))
        if always7:
            count = max(0, 7 - len(frozen_minions) - spell_slot_reserved)

        # Guiding Candle: first N refreshes only contain Tier 6 minions
        guiding = player.get_tag(GameTag.GUIDING_CANDLE_REFRESHES, 0)
        if guiding > 0:
            player.set_tag(GameTag.GUIDING_CANDLE_REFRESHES, guiding - 1)
            drawn = self.minion_pool.draw(6, count=count, race_filter=self.active_tribes)
        elif anomaly_allowed_tiers:
            # Anomaly tier filter: draw minions only from allowed tiers.
            # Pool is pre-pruned at game start (tiers + tribes), so we can
            # draw exactly `count` minions without needing oversampling.
            allowed = set(anomaly_allowed_tiers)
            max_tier = min(max(allowed), player.tavern_tier)
            drawn = self.minion_pool.draw(max_tier, count=count, race_filter=self.active_tribes)
        elif hasattr(player, '_tavern_min_tier') and player._tavern_min_tier > 1:
            # Player-level tier filter (e.g. Bob-blehead trinket: no tier 1-2)
            min_t = player._tavern_min_tier
            drawn = self.minion_pool.draw(tavern_tier, count=count, min_tier=min_t, race_filter=self.active_tribes)
        elif (self.active_anomaly is not None
                and not isinstance(self.active_anomaly, bool)
                and getattr(self.active_anomaly, '_only_current_tier', False)):
            drawn = self.minion_pool.draw(player.tavern_tier, count=count,
                                          min_tier=player.tavern_tier,
                                          race_filter=self.active_tribes)
        else:
            drawn = self.minion_pool.draw(tavern_tier, count=count, race_filter=self.active_tribes)
        player.tavern.clear()
        # Add frozen minions first (they persist across auto-refresh only)
        for m in frozen_minions:
            m.zone = Zone.TAVERN
            player.tavern.append(m)
        # Draw new minions
        for card_id in drawn:
            minion = self.create_minion(card_id)
            minion.controller = player
            minion.zone = Zone.TAVERN
            # Apply persistent tavern buffs (e.g. Felemental, Dune Dweller)
            for tb in player.tavern_buffs:
                if tb.matches(minion):
                    from hsrl.core.actions import BuffEnchantment
                    minion.add_buff(BuffEnchantment(atk=tb.atk, health=tb.health))
                    minion.set_tag(GameTag.HEALTH, minion.max_health)
            player.tavern.append(minion)
        # Add 1 tavern spell (fixed: every refresh provides 1 spell)
        if self.spell_pool is not None and (not always7 or len(player.tavern) < 7):
            spells_drawn = self.spell_pool.draw(tavern_tier, count=1)
            for card_id in spells_drawn:
                spell = self.create_spell(card_id)
                spell.controller = player
                spell.zone = Zone.TAVERN
                player.tavern.append(spell)
        self._normalize_tavern(player)
        # Broadcast TAVERN_REFRESH for "After the Tavern is Refreshed" cards
        self.broadcast(TAVERN_REFRESH, player)
        # Dispatch counter-based trinket triggers
        self._dispatch_trinket_event(player, "on_tavern_refresh")
        self._normalize_tavern(player)

    def buy_minion(self, player: Player, minion: "Minion") -> None:
        """Buy a minion from the tavern and add it to hand."""
        from hsrl.core.actions import SpendGold
        if minion not in player.tavern:
            return
        # Hand must have room before spending gold (standard BG rule)
        if len(player.hand) >= MAX_HAND_SIZE:
            return
        cost = minion.get_tag(GameTag.COST, 3)
        # Anomaly: minions cost equals their tier (No Tier 1, cost = tier)
        anomaly = self.active_anomaly
        if anomaly is not None and not isinstance(anomaly, bool):
            if getattr(anomaly, '_cost_equals_tier', False):
                cost = minion.data.tech_level
            if getattr(anomaly, '_minions_cost_2', False):
                cost = 2
            if getattr(anomaly, '_minions_cost_1', False):
                cost = 1
        minion_cost_override = player.get_tag(GameTag.TAVERN_MINION_COST_OVERRIDE, 0)
        if minion_cost_override > 0:
            cost = minion_cost_override
        # Electrode Attractor: magnetic mechs cost (2)
        if minion.has_tag(GameTag.MAGNETIC) and player.get_tag(GameTag.MAGNETIC_COST_OVERRIDE, 0) > 0:
            cost = player.get_tag(GameTag.MAGNETIC_COST_OVERRIDE)
        # Health cost: Pilgrimp Sticker (player aura) or Leeching Felhound (self)
        health_cost_demon_charges = player.get_tag(GameTag.HEALTH_COST_DEMON, 0)
        player_health_cost_demon = (
            health_cost_demon_charges > 0
            and minion.race in (Race.DEMON, Race.ALL)
        )
        health_cost_demon = (
            minion.has_tag(GameTag.HEALTH_COST_DEMON)
            or player_health_cost_demon
        )
        gold_spent = 0
        queued_before_buy = len(self._action_queue)
        if health_cost_demon and player.health > cost:
            from hsrl.core.actions import DealDamageToHero
            self.queue_action(DealDamageToHero(player, cost))
            if player_health_cost_demon:
                player.set_tag(
                    GameTag.HEALTH_COST_DEMON,
                    max(0, health_cost_demon_charges - 1),
                )
        else:
            if player.gold < cost:
                return
            gold_spent = cost
            if gold_spent > 0:
                self.queue_action(SpendGold(player, gold_spent))
        player.tavern.remove(minion)
        self._normalize_tavern(player)
        self.add_to_hand(player, minion)
        # Minion is already removed from pool during refresh_tavern
        buy_followups = self._extract_queued_actions_since(queued_before_buy)
        self._resolve_actions_before_existing_queue(buy_followups)
        self.broadcast(CARD_BOUGHT, minion, player)
        self.broadcast("MINION_BOUGHT", minion, player)
        # Trigger trinket on_buy scripts
        for trinket in player.trinkets:
            on_buy = trinket.on_buy
            if on_buy:
                if isinstance(on_buy, (list, tuple)):
                    for action in on_buy:
                        self.queue_action(action, source=trinket)
                else:
                    self.queue_action(on_buy, source=trinket)
        # Dispatch counter-based trinket triggers
        self._dispatch_trinket_event(player, "on_minion_bought")
        self._increment_quest_progress(player)
        # Anomaly: auto-refresh tavern after each purchase
        anomaly = self.active_anomaly
        if anomaly is not None and not isinstance(anomaly, bool):
            if getattr(anomaly, '_auto_refresh_after_buy', False):
                self.refresh_tavern(player)

    def buy_spell(self, player: Player, spell) -> None:
        """Buy a spell from the tavern and add it to hand."""
        from hsrl.core.actions import SpendGold
        if spell not in player.tavern:
            return
        # Hand must have room before spending gold
        if len(player.hand) >= MAX_HAND_SIZE:
            return
        cost = spell.get_tag(GameTag.COST, 0)
        # Apply NEXT_SPELL_COST_REDUCTION discount
        discount = player.get_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 0)
        actual_cost = max(0, cost - discount)
        used_battlecruiser_free_upgrade = False
        if spell.get_tag("is_battlecruiser_upgrade", False):
            free_upgrades = sum(
                m.get_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_PER_TURN, 0)
                for m in player.get_board_minions()
                if m.get_tag(GameTag.CARD_ID, "") in ("BG31_HERO_801pt", "BG31_HERO_801pt_G")
            )
            used = player.get_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_USED, 0)
            if used < free_upgrades:
                actual_cost = 0
                used_battlecruiser_free_upgrade = True
        # Bazaar Sticker: one spell per turn buyable with health
        health_cost_spell_charges = player.get_tag(GameTag.HEALTH_COST_SPELL, 0)
        health_cost_spell = health_cost_spell_charges > 0
        gold_spent = 0
        queued_before_buy = len(self._action_queue)
        if health_cost_spell and actual_cost > 0 and player.health > actual_cost:
            from hsrl.core.actions import DealDamageToHero
            self.queue_action(DealDamageToHero(player, actual_cost))
            player.set_tag(
                GameTag.HEALTH_COST_SPELL,
                max(0, health_cost_spell_charges - 1),
            )
        else:
            if player.gold < actual_cost:
                return
            gold_spent = actual_cost
            if gold_spent > 0:
                self.queue_action(SpendGold(player, gold_spent))
        # Consume discount
        if discount > 0 and not used_battlecruiser_free_upgrade:
            player.set_tag(GameTag.NEXT_SPELL_COST_REDUCTION, 0)
        if used_battlecruiser_free_upgrade:
            used = player.get_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_USED, 0)
            player.set_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_USED, used + 1)
        player.tavern.remove(spell)
        self._normalize_tavern(player)
        self.add_to_hand(player, spell, check_triple=False)
        buy_followups = self._extract_queued_actions_since(queued_before_buy)
        self._resolve_actions_before_existing_queue(buy_followups)
        self.broadcast(CARD_BOUGHT, spell, player)
        if spell.get_tag("casts_when_bought", False) and spell in player.hand:
            self.play_spell(player, spell)

    def _charge_recruit_turn_time(self, player: Player, action: str) -> bool:
        """Spend active recruit timer budget for generated/manual actions.

        Most code paths do not run under a policy timer, so this is a no-op
        unless StrategicRecruitPolicy has installed an active timer for the
        same recruit-phase player.
        """
        if self.in_combat:
            return True
        timer = getattr(self, "_active_recruit_turn_timer", None)
        active_player = getattr(self, "_active_recruit_turn_player", None)
        policy = getattr(self, "_active_recruit_turn_policy", None)
        if timer is None or active_player is not player:
            return True
        spend = getattr(policy, "_spend_turn_time", None) if policy is not None else None
        if spend is not None:
            return bool(spend(timer, action))
        return bool(timer.spend(action, self._default_recruit_turn_action_seconds(action)))

    @staticmethod
    def _default_recruit_turn_action_seconds(action: str) -> float:
        from hsrl.agents.strategic_policy import StrategicRecruitPolicy

        return float(StrategicRecruitPolicy.turn_timer_action_seconds.get(action, 1.0))

    @staticmethod
    def _default_recruit_turn_budget_seconds(turn: int) -> float:
        from hsrl.agents.strategic_policy import StrategicRecruitPolicy

        return min(
            StrategicRecruitPolicy.turn_timer_max_seconds,
            StrategicRecruitPolicy.turn_timer_base_seconds
            + max(0, turn - 1) * StrategicRecruitPolicy.turn_timer_seconds_per_turn,
        )

    @staticmethod
    def _default_recruit_turn_max_actions() -> int | None:
        from hsrl.agents.strategic_policy import StrategicRecruitPolicy

        return StrategicRecruitPolicy.turn_timer_max_actions

    def _start_auto_recruit_turn_timer(self, player: Player):
        if getattr(self, "_active_recruit_turn_timer", None) is not None:
            return None
        from hsrl.agents.strategic_policy import RecruitTurnTimer

        turn = max(1, int(self.turn or 1))
        timer = RecruitTurnTimer(
            turn=turn,
            budget_seconds=self._default_recruit_turn_budget_seconds(turn),
            max_actions=self._default_recruit_turn_max_actions(),
        )
        self._active_recruit_turn_timer = timer
        self._active_recruit_turn_policy = None
        self._active_recruit_turn_player = player
        return timer

    def _finish_auto_recruit_turn_timer(self, player: Player, timer) -> None:
        if timer is None:
            return
        summary = timer.to_summary()
        summaries = list(getattr(player, "_recruit_timer_summaries", []) or [])
        summaries.append(summary)
        player._recruit_timer_summaries = summaries
        player._last_recruit_timer_summary = summary
        if getattr(self, "_active_recruit_turn_timer", None) is timer:
            self._active_recruit_turn_timer = None
            self._active_recruit_turn_policy = None
            self._active_recruit_turn_player = None

    def play_spell(self, player: Player, spell) -> None:
        """Cast a tavern spell from hand: broadcast TAVERN_SPELL_CAST, return to pool.

        If the spell has an on_play effect (e.g. Spellcraft spells), it is triggered
        before the TAVERN_SPELL_CAST broadcast.
        """
        from hsrl.core.actions import CastTavernSpell
        if spell not in player.hand:
            return
        if spell.get_tag(GameTag.LOCKED_IN_HAND_TURNS, 0) > 0:
            return
        if not self._charge_recruit_turn_time(player, "play_spell"):
            return
        play_actions = []
        # Trigger on_play effect for Spellcraft and other cast-triggered spells
        on_play_action = spell.on_play
        if on_play_action:
            if isinstance(on_play_action, (list, tuple)):
                for a in on_play_action:
                    if a is not None:
                        play_actions.append((a, spell))
            else:
                play_actions.append((on_play_action, spell))
        # Broadcast for Spellcraft-specific events
        if spell.has_tag(GameTag.SPELLCRAFT_SPELL):
            self.broadcast("SPELLCRAFT_CAST", spell, player)
        # Trigger trinket on_play effects (whenever you play a card)
        play_actions.extend(
            self._collect_trinket_event_actions(
                player,
                "on_play",
                played_card=spell,
            )
        )
        # Track last spell card id for "replay last spell" effects
        spell_card_id = spell.get_tag(GameTag.CARD_ID)
        player.set_tag(GameTag.LAST_SPELL_CARD_ID, spell_card_id)
        play_actions.append((CastTavernSpell(player, spell_card_id, precharged=True), spell))
        player.hand.remove(spell)
        spell.zone = Zone.REMOVED
        # Return to shared spell pool
        card_id = spell_card_id
        if self.spell_pool and self.spell_pool.is_pool_spell(card_id):
            self.spell_pool.return_card(card_id)
        self._increment_quest_progress(player)
        play_action_tuples = [
            (action, action_source, None)
            for action, action_source in play_actions
        ]
        if getattr(self, "_resolving_queue_depth", 0) > 0:
            self._resolve_actions_before_existing_queue(play_action_tuples)
        else:
            for action, action_source, action_target in reversed(play_action_tuples):
                self.queue_action_front(
                    action,
                    source=action_source,
                    target=action_target,
                )
            self.resolve_queue()

    def use_hero_power(self, player: Player) -> None:
        """Use the player's hero power. Handles cost deduction, usage flag, and script execution."""
        from hsrl.core.actions import UseHeroPower
        self.queue_action(UseHeroPower(player), source=player)
        self.resolve_queue()

    def sell_minion(self, player: Player, minion: Minion) -> None:
        """Sell a minion: return gold, trigger on-sell effects, return to pool."""
        from hsrl.core.actions import GainGold
        # Trigger on-sell effect if minion has one
        sell_action = minion.on_sell
        # Return 1 Gold (or 0 if anomaly overrides)
        sell_price = 0 if (self.active_anomaly is not None
                           and not isinstance(self.active_anomaly, bool)
                           and getattr(self.active_anomaly, '_sell_price_0', False)) else 1
        # Selling is a zone move, not a death. Commit the sale before
        # broadcasting MINION_SOLD so listeners observe post-sale state.
        if minion in player.board:
            player.board.remove(minion)
            self._update_zone_positions(player.board)
        minion.zone = Zone.REMOVED
        minion.set_tag(GameTag.ZONE_POSITION, 0)
        minion.set_tag(GameTag.DEAD, False)

        # Return to shared pool
        if minion.controller and hasattr(minion, 'is_golden'):
            if self.minion_pool:
                card_id = minion.get_tag(GameTag.CARD_ID)
                if self.minion_pool.is_pool_minion(card_id):
                    copies = 3 if minion.is_golden else 1
                    self.minion_pool.return_card(card_id, copies)

        if sell_price > 0:
            GainGold(player, sell_price).trigger(player, self)
        if sell_action:
            if isinstance(sell_action, (list, tuple)):
                for action in sell_action:
                    self.queue_action(action, source=minion)
            else:
                self.queue_action(sell_action, source=minion)
        # Broadcast MINION_SOLD event
        self.broadcast("MINION_SOLD", minion, player)
        # Dispatch counter-based trinket triggers
        self._dispatch_trinket_event(player, "on_minion_sold")
        self._increment_quest_progress(player)
        self.resolve_queue()

    # ── Entity lifecycle ──

    def create_minion(self, card_id: str) -> Minion:
        """Create a new minion from the card database.
        Auto-registers missing cards from bg_cards.json if needed.
        Returns None if card_id cannot be found anywhere.
        """
        if self.card_db is None:
            raise RuntimeError("No card database set")
        from hsrl.core.generated_cards import should_refresh_existing_bg_card
        if should_refresh_existing_bg_card(card_id):
            self._auto_register_card(card_id)
        try:
            minion = self.card_db.create_minion(card_id, game=self)
        except KeyError:
            # Auto-register missing token from bg_cards.json
            self._auto_register_card(card_id)
            try:
                minion = self.card_db.create_minion(card_id, game=self)
            except KeyError:
                return None  # Card not found anywhere
        minion.entity_id = self._next_entity_id
        self._next_entity_id += 1
        self.broadcast(ENTITY_CREATED, minion)
        # Auto-golden if ALL_MINIONS_GOLDEN anomaly is active
        if (self.active_anomaly is not None
                and not isinstance(self.active_anomaly, bool)
                and self.active_anomaly.has_tag(GameTag.ALL_MINIONS_GOLDEN)):
            minion.set_tag(GameTag.GOLDEN, True)
            minion.atk = minion.atk * 2
            minion.health = minion.health * 2
        return minion

    def _auto_register_card(self, card_id: str) -> None:
        """Auto-register a missing card from bg_cards.json data."""
        from hsrl.core.generated_cards import ensure_bg_card_registered

        ensure_bg_card_registered(self, card_id)

    def create_spell(self, card_id: str):
        """Create a new spell from the card database.
        Auto-registers missing cards from bg_cards.json if needed.
        """
        if self.card_db is None:
            raise RuntimeError("No card database set")
        try:
            spell = self.card_db.create_spell(card_id, game=self)
        except KeyError:
            self._auto_register_card(card_id)
            try:
                spell = self.card_db.create_spell(card_id, game=self)
            except KeyError:
                # Fallback: create as minion (spell token)
                try:
                    return self.create_minion(card_id)
                except (KeyError, RuntimeError):
                    return None
        spell.entity_id = self._next_entity_id
        self._next_entity_id += 1
        self.broadcast(ENTITY_CREATED, spell)
        return spell

    def create_player(self, card_id: str) -> Player:
        """Create a player (hero) from the card database."""
        if self.card_db is None:
            raise RuntimeError("No card database set")
        data = self.card_db.get(card_id)
        if data is None:
            raise KeyError(f"Unknown hero card id: {card_id}")
        player = Player(data, game=self)
        player.entity_id = self._next_entity_id
        self._next_entity_id += 1
        self.broadcast(ENTITY_CREATED, player)
        return player

    # ── Action queue ──

    def queue_action(self, action: Action, source: Optional[BaseEntity] = None, target: Optional[BaseEntity] = None) -> None:
        """Queue an action for resolution."""
        if source is None:
            source = self.players[0] if self.players else None
        self._action_queue.append((action, source, target))

    def queue_action_front(self, action: Action, source: Optional[BaseEntity] = None, target: Optional[BaseEntity] = None) -> None:
        """Queue an action to run before already queued follow-ups."""
        if source is None:
            source = self.players[0] if self.players else None
        self._action_queue.insert(0, (action, source, target))

    def add_to_hand(
        self,
        player: Player,
        entity,
        check_triple: bool = True,
        immediate: bool = False,
    ) -> bool:
        """Move an entity into a player's hand and run hand-entry hooks."""
        if player is None or entity is None:
            return False
        if entity in player.hand:
            entity.controller = player
            entity.zone = Zone.HAND
            entity.set_tag(GameTag.ZONE_POSITION, 0)
            return True
        if len(player.hand) >= MAX_HAND_SIZE:
            return False

        old_controller = getattr(entity, "controller", None)
        owners = []
        if old_controller is not None and hasattr(old_controller, "hand"):
            owners.append(old_controller)
        for candidate in getattr(self, "players", []):
            if candidate is not None and candidate not in owners:
                owners.append(candidate)

        for owner in owners:
            board_changed = False
            tavern_changed = False
            while entity in getattr(owner, "hand", []):
                owner.hand.remove(entity)
            while entity in getattr(owner, "tavern", []):
                owner.tavern.remove(entity)
                tavern_changed = True
            while entity in getattr(owner, "board", []):
                owner.board.remove(entity)
                board_changed = True
            while entity in getattr(owner, "graveyard", []):
                owner.graveyard.remove(entity)
            if board_changed:
                self._update_zone_positions(owner.board)
            if tavern_changed:
                self._normalize_tavern(owner)

        entity.controller = player
        entity.zone = Zone.HAND
        entity.set_tag(GameTag.ZONE_POSITION, 0)
        player.hand.append(entity)
        self.broadcast("ADD_TO_HAND", player, entity)

        scripts = getattr(getattr(entity, "data", None), "scripts", None)
        enter_hand_fn = getattr(scripts, "on_enter_hand", None) if scripts else None
        if callable(enter_hand_fn):
            result = enter_hand_fn(entity, self)
            if result is not None:
                enter_hand_actions = []
                if isinstance(result, (list, tuple)):
                    for action in result:
                        if action is not None:
                            enter_hand_actions.append(action)
                elif isinstance(result, Action):
                    enter_hand_actions.append(result)
                if immediate:
                    for action in reversed(enter_hand_actions):
                        self.queue_action_front(action, source=entity)
                else:
                    for action in enter_hand_actions:
                        self.queue_action(action, source=entity)

        if check_triple and isinstance(entity, Minion):
            self._check_for_triple(player, entity)
        return True

    def schedule_turn_action(self, turn: int, callback) -> None:
        """Schedule a callback to fire at the start of turn N.
        callback receives (game, turn) and can queue actions.
        """
        if turn not in self._turn_schedule:
            self._turn_schedule[turn] = []
        self._turn_schedule[turn].append(callback)

    def process_deferred_actions(self) -> None:
        """Execute all deferred actions and turn-scheduled callbacks."""
        # Turn-scheduled callbacks
        callbacks = self._turn_schedule.pop(self.turn, [])
        for cb in callbacks:
            cb(self, self.turn)
        # Deferred actions
        for player, action in self._deferred_actions:
            self.queue_action(action, source=player)
        self._deferred_actions.clear()
        self.resolve_queue()

    # ── Event broadcasting ──

    def broadcast(self, event_name: str, *args) -> None:
        """Broadcast an event to all registered listeners.
        The first positional arg (if any BaseEntity) is passed as target to the action trigger.
        """
        depth = getattr(self, "_event_depth", 0)
        stack = getattr(self, "_event_stack", None)
        if stack is None:
            stack = []
            self._event_stack = stack
        if depth >= self._MAX_EVENT_DEPTH:
            path = " -> ".join(stack + [event_name])
            raise RuntimeError(f"Event recursion exceeded {self._MAX_EVENT_DEPTH}: {path}")

        self._event_depth = depth + 1
        stack.append(event_name)
        to_remove = []
        try:
            for item in list(self._event_listeners):
                if item not in self._event_listeners:
                    continue
                entity, listener = item
                if not self._listener_entity_is_active(entity):
                    if isinstance(entity, Minion) and not self.in_combat:
                        to_remove.append(item)
                    continue
                if event_name == START_OF_COMBAT and args:
                    target_player = args[0]
                    owner = entity if isinstance(entity, Player) else getattr(entity, "controller", None)
                    if isinstance(target_player, Player) and owner is not None and owner is not target_player:
                        continue
                if listener.check(event_name, args):
                    # Pass the first arg as target — convention is first arg is the relevant entity
                    target = args[0] if args else None
                    listener.action.trigger(entity, self, target)
                    if listener.once:
                        to_remove.append((entity, listener))
            for item in to_remove:
                if item in self._event_listeners:
                    self._event_listeners.remove(item)
            if event_name == TAVERN_REFRESH and args and isinstance(args[0], Player):
                self._normalize_tavern(args[0])
        finally:
            stack.pop()
            self._event_depth = depth

    def _listener_entity_is_active(self, entity: BaseEntity) -> bool:
        if not isinstance(entity, Minion):
            return True
        if entity.dead:
            return False
        if entity.get_tag(GameTag.DORMANT, False) or entity.get_tag(GameTag.MAIEV_DORMANT, False):
            return False
        owner = getattr(entity, "controller", None)
        if entity.zone == Zone.PLAY:
            return owner is not None and entity in getattr(owner, "board", [])
        if entity.zone == Zone.HAND:
            return owner is not None
        return False

    def _battlecries_are_doubled(self, player: Player) -> bool:
        """Return whether this player's battlecries currently trigger twice."""
        if player.get_tag(GameTag.BATTLECRY_DOUBLED, False):
            return True
        return any(
            m.zone == Zone.PLAY
            and not m.dead
            and not m.has_tag(GameTag.SILENCED)
            and m.get_tag(GameTag.BATTLECRY_DOUBLED, False)
            for m in player.board
        )

    def _end_of_turns_are_doubled(self, player: Player) -> bool:
        """Return whether this player's end-of-turn effects currently trigger twice."""
        if player.get_tag(GameTag.END_OF_TURN_DOUBLED, False):
            return True
        return any(
            m.zone == Zone.PLAY
            and not m.dead
            and not m.has_tag(GameTag.SILENCED)
            and m.get_tag(GameTag.END_OF_TURN_DOUBLED, False)
            for m in player.board
        )

    def register_listener(self, entity: BaseEntity, listener: "EventListener") -> None:
        self._event_listeners.append((entity, listener))

    def unregister_listener(self, entity: BaseEntity, listener: "EventListener") -> None:
        if (entity, listener) in self._event_listeners:
            self._event_listeners.remove((entity, listener))

    def unregister_all_listeners_for_entity(self, entity: BaseEntity) -> None:
        """Remove all event listeners registered by an entity."""
        self._event_listeners = [
            (e, l) for (e, l) in self._event_listeners if e is not entity
        ]

    def _value_refs_any_entity(self, value, entities: tuple, seen: Optional[set] = None) -> bool:
        if value is None:
            return False
        if any(value is entity for entity in entities):
            return True
        if seen is None:
            seen = set()
        marker = id(value)
        if marker in seen:
            return False
        if isinstance(value, Action):
            seen.add(marker)
            return self._value_refs_any_entity(value.__dict__, entities, seen)
        if isinstance(value, dict):
            seen.add(marker)
            return any(
                self._value_refs_any_entity(key, entities, seen)
                or self._value_refs_any_entity(val, entities, seen)
                for key, val in value.items()
            )
        if isinstance(value, (list, tuple, set, frozenset)):
            seen.add(marker)
            return any(self._value_refs_any_entity(item, entities, seen) for item in value)
        return False

    def _discard_state_for_entities(self, entities) -> None:
        """Remove temporary-entity state that must not survive combat restore."""
        entity_refs = tuple(entity for entity in entities if entity is not None)
        if not entity_refs:
            return
        self._event_listeners = [
            (entity, listener)
            for entity, listener in self._event_listeners
            if not self._value_refs_any_entity(entity, entity_refs)
            and not self._value_refs_any_entity(
                getattr(listener, "__dict__", listener),
                entity_refs,
            )
        ]
        self._action_queue = [
            (action, source, target)
            for action, source, target in self._action_queue
            if not self._value_refs_any_entity((action, source, target), entity_refs)
        ]
        self._pending_targeted_queue = [
            action
            for action in self._pending_targeted_queue
            if not self._value_refs_any_entity(action, entity_refs)
        ]
        if self._pending_choice is not None and self._value_refs_any_entity(
            getattr(self._pending_choice, "__dict__", self._pending_choice),
            entity_refs,
        ):
            self._pending_choice = None

    # ── Board helpers ──

    def get_board(self, player: Player) -> List[Minion]:
        return player.board

    def get_living_enemies(self, player: Player) -> List[Minion]:
        """Return all living enemy minions across all opponents.
        For 1v1 combat simulation this returns the specific opponent's board."""
        combat_board = self.get_current_combat_opponent_board(player)
        if combat_board is not None:
            return [m for m in combat_board if not m.dead]

        enemies = []
        for p in self.players:
            if p is player:
                continue
            if p.is_alive:
                enemies.extend(p.get_board_minions())
        return enemies

    def is_random_targetable_minion(self, minion: Minion) -> bool:
        """Return whether a minion can be selected by random/attack targeting."""
        if minion is None or minion.dead:
            return False
        if minion.get_tag(GameTag.DORMANT, False) or minion.get_tag(GameTag.MAIEV_DORMANT, False):
            return False
        if minion.get_tag(GameTag.STEALTH, False):
            return False
        if minion.get_tag(GameTag.IMMUNE, False):
            return False
        if minion.get_tag(GameTag.UNTARGETABLE, False):
            return False
        return True

    def get_targetable_enemies(self, player: Player) -> List[Minion]:
        """Return enemy minions eligible for random target effects."""
        return [
            minion
            for minion in self.get_living_enemies(player)
            if self.is_random_targetable_minion(minion)
        ]

    def get_opponent(self, player: Player) -> Optional[Player]:
        """Get the current combat opponent.
        In full game this would use matchup system; here we pick a random alive opponent."""
        current = self.get_current_combat_opponent(player)
        if current is not None:
            return current
        candidates = [p for p in self.players if p is not player and p.is_alive]
        if not candidates:
            return None
        return self.rng.choice(candidates)

    def get_current_combat_opponent(self, player: Player) -> Optional[Player]:
        """Return the opponent for the combat pair currently being resolved."""
        return self._current_combat_opponents.get(player)

    def get_current_combat_opponent_board(self, player: Player) -> Optional[List[Minion]]:
        """Return the active opponent board for pair or ghost combat."""
        opponent = self.get_current_combat_opponent(player)
        if opponent is not None:
            return opponent.board
        return self._current_ghost_combat_boards.get(player)

    def move_to_board(
        self,
        player: Player,
        minion: Optional[Minion],
        position: Optional[int] = None,
    ) -> bool:
        """Move a minion to board without firing summon/play events.

        Use this for swap/move effects that change zones but are not summons.
        Summon effects should call summon() instead.
        """
        if player is None or minion is None:
            return False
        already_on_board = minion in player.board
        if not already_on_board and len(player.board) >= 7:
            return False

        old_controller = getattr(minion, "controller", None)
        owners = []
        if old_controller is not None and hasattr(old_controller, "board"):
            owners.append(old_controller)
        for candidate in getattr(self, "players", []):
            if candidate is not None and candidate not in owners:
                owners.append(candidate)

        for owner in owners:
            board_changed = False
            tavern_changed = False
            while minion in getattr(owner, "hand", []):
                owner.hand.remove(minion)
            while minion in getattr(owner, "tavern", []):
                owner.tavern.remove(minion)
                tavern_changed = True
            while minion in getattr(owner, "board", []):
                owner.board.remove(minion)
                board_changed = True
            while minion in getattr(owner, "graveyard", []):
                owner.graveyard.remove(minion)
            if board_changed:
                self._update_zone_positions(owner.board)
            if tavern_changed:
                self._normalize_tavern(owner)

        minion.controller = player
        minion.zone = Zone.PLAY
        if position is None or position > len(player.board):
            position = len(player.board)
        if position < 0:
            position = 0
        player.board.insert(position, minion)
        self._update_zone_positions(player.board)
        return True

    # ── Secrets ──

    _MAX_SECRETS = 5

    def put_secret(self, player: Player, secret) -> bool:
        """Put a Secret into a player's battlefield secret zone."""
        if player is None or secret is None:
            return False
        if secret in player.secrets:
            secret.controller = player
            secret.zone = Zone.SECRET
            return True
        if len(player.secrets) >= self._MAX_SECRETS:
            return False
        card_id = secret.get_tag(GameTag.CARD_ID, "")
        if any(s.get_tag(GameTag.CARD_ID, "") == card_id for s in player.secrets):
            return False

        old_controller = getattr(secret, "controller", None)
        owners = []
        if old_controller is not None and hasattr(old_controller, "hand"):
            owners.append(old_controller)
        for candidate in getattr(self, "players", []):
            if candidate is not None and candidate not in owners:
                owners.append(candidate)

        for owner in owners:
            board_changed = False
            tavern_changed = False
            while secret in getattr(owner, "hand", []):
                owner.hand.remove(secret)
            while secret in getattr(owner, "tavern", []):
                owner.tavern.remove(secret)
                tavern_changed = True
            while secret in getattr(owner, "board", []):
                owner.board.remove(secret)
                board_changed = True
            while secret in getattr(owner, "graveyard", []):
                owner.graveyard.remove(secret)
            while secret in getattr(owner, "secrets", []):
                owner.secrets.remove(secret)
            if board_changed:
                self._update_zone_positions(owner.board)
            if tavern_changed:
                self._normalize_tavern(owner)

        secret.controller = player
        secret.zone = Zone.SECRET
        player.secrets.append(secret)
        self.broadcast(SECRET_PLAYED, secret, player)
        return True

    def remove_secret(self, player: Player, secret) -> None:
        if player is not None and secret in player.secrets:
            player.secrets.remove(secret)
        secret.zone = Zone.REMOVED
        self.broadcast(SECRET_REMOVED, secret, player)

    def _queue_secret_actions(self, result, secret) -> bool:
        if result is None or result is False:
            return False
        cancel = False
        actions = ()
        if isinstance(result, SecretTriggerResult):
            cancel = result.cancel
            actions = result.actions or ()
        elif isinstance(result, dict):
            cancel = bool(result.get("cancel", False))
            actions = result.get("actions") or ()
        elif isinstance(result, Action):
            actions = (result,)
        elif isinstance(result, (list, tuple)):
            actions = result
        elif result is True:
            actions = ()
        else:
            actions = (result,)
        for action in actions:
            self.queue_action(action, source=secret)
        return cancel

    def _secret_reaction_owners(self, acting_player: Player) -> List[Player]:
        opponent = self.get_current_combat_opponent(acting_player)
        if opponent is not None:
            return [opponent]
        # Direct unit tests and isolated two-player simulations often do not set
        # a combat pairing; in that case the only other player is the opponent.
        if len(self.players) == 2:
            return [p for p in self.players if p is not acting_player]
        return []

    def trigger_secret_event(self, acting_player: Player, event_name: str, **kwargs) -> bool:
        """Trigger opponent Secrets for a reaction event.

        Returns True when any triggered Secret cancels the underlying event.
        """
        cancelled = False
        for owner in self._secret_reaction_owners(acting_player):
            for secret in list(getattr(owner, "secrets", [])):
                scripts = getattr(getattr(secret, "data", None), "scripts", None)
                trigger = getattr(scripts, "secret_trigger", None) if scripts else None
                if not callable(trigger):
                    continue
                result = trigger(
                    secret,
                    self,
                    event_name=event_name,
                    acting_player=acting_player,
                    **kwargs,
                )
                if result is None or result is False:
                    continue
                self.remove_secret(owner, secret)
                self.broadcast(SECRET_TRIGGERED, secret, owner, event_name)
                cancelled = self._queue_secret_actions(result, secret) or cancelled
                if cancelled:
                    return True
        return cancelled

    def _extract_queued_actions_since(self, queue_index: int):
        queued_actions = self._action_queue[queue_index:]
        del self._action_queue[queue_index:]
        return queued_actions

    def _resolve_actions_before_existing_queue(self, queued_actions) -> None:
        """Resolve an immediate action block without draining older siblings."""
        if not queued_actions:
            return
        saved_queue = list(self._action_queue)
        self._action_queue = list(queued_actions)
        try:
            self.resolve_queue()
        finally:
            self._action_queue = list(self._action_queue) + saved_queue

    # ── Summoning ──

    def summon(
        self,
        player: Player,
        minion: Optional[Minion],
        position: Optional[int] = None,
        played: bool = False,
        immediate: bool = False,
    ) -> bool:
        """Put a minion onto a player's board."""
        if player is None or minion is None:
            return False
        if minion in player.board:
            return False
        if len(player.board) >= 7:
            # Board is full; minion is not summoned (standard BG rule)
            self.broadcast(MINION_OVERFLOW, minion, player)
            return False

        old_controller = getattr(minion, "controller", None)
        owners = []
        if old_controller is not None and hasattr(old_controller, "board"):
            owners.append(old_controller)
        for candidate in getattr(self, "players", []):
            if candidate is not None and candidate not in owners:
                owners.append(candidate)

        for owner in owners:
            board_changed = False
            tavern_changed = False
            while minion in getattr(owner, "hand", []):
                owner.hand.remove(minion)
            while minion in getattr(owner, "tavern", []):
                owner.tavern.remove(minion)
                tavern_changed = True
            while minion in getattr(owner, "board", []):
                owner.board.remove(minion)
                board_changed = True
            while minion in getattr(owner, "graveyard", []):
                owner.graveyard.remove(minion)
            if board_changed:
                self._update_zone_positions(owner.board)
            if tavern_changed:
                self._normalize_tavern(owner)

        minion.controller = player
        minion.zone = Zone.PLAY
        if position is None or position > len(player.board):
            position = len(player.board)
        if position < 0:
            position = 0
        player.board.insert(position, minion)
        self._update_zone_positions(player.board)
        if played and minion.race == Race.ELEMENTAL:
            self.broadcast(ELEMENTAL_PLAYED, minion, player)
        self.broadcast(SUMMON, minion, player)
        # Trinket: summon in active combat. The phase can still be COMBAT
        # while end-combat listeners queue post-combat effects, so require
        # the live combat flag too.
        if self.step == Step.COMBAT and self.in_combat:
            self._combat_summon_log.append(minion)
            self._dispatch_trinket_event(player, "on_summon_in_combat",
                                          immediate=immediate,
                                          summoned=minion)
        if played:
            # Broadcast for "after you play a card" effects before this minion
            # registers its own listeners, so it cannot catch its own play.
            self.broadcast(MINION_PLAYED, minion, player)
        # Trigger on_summon script AFTER broadcasts so "After you play X"
        # listeners don't catch the minion's own play event.
        on_summon_action = minion.on_summon
        if on_summon_action:
            on_summon_actions = []
            if isinstance(on_summon_action, (list, tuple)):
                for action in on_summon_action:
                    if action is not None:
                        on_summon_actions.append(action)
            else:
                on_summon_actions.append(on_summon_action)
            if immediate:
                for action in reversed(on_summon_actions):
                    self.queue_action_front(action, source=minion)
            else:
                for action in on_summon_actions:
                    self.queue_action(action, source=minion)
        return True
    def play_minion(self, player: Player, minion: Minion,
                    position: Optional[int] = None,
                    magnetic_target: Optional[Minion] = None) -> None:
        """Play a minion from hand to the board during recruit phase.

        Triggers battlecry, checks for triple reward (if golden),
        then checks for triple combination.

        If magnetic_target is provided and minion has MAGNETIC, attach
        the magnetic minion to the target Mech instead of summoning it.
        """
        if minion not in player.hand:
            return
        if minion.get_tag(GameTag.LOCKED_IN_HAND_TURNS, 0) > 0:
            return

        # Magnetic attachment path
        if magnetic_target is not None and minion.magnetic:
            # Validate target: same controller, alive on board, valid race
            target_race = magnetic_target.race
            if magnetic_target.controller != player:
                return
            if magnetic_target.dead or magnetic_target.zone != Zone.PLAY:
                return
            card_id = minion.get_tag(GameTag.CARD_ID)
            if card_id == "BG31_859":
                # Technical Element: can magnetize to Mechs and Elementals
                if target_race not in (Race.MECH, Race.ELEMENTAL):
                    return
            elif target_race != Race.MECH:
                return
            queued_before_secret = len(self._action_queue)
            secret_cancelled = self.trigger_secret_event(
                player,
                BEFORE_MINION_PLAYED,
                minion=minion,
                magnetic_target=magnetic_target,
            )
            secret_followups = self._extract_queued_actions_since(queued_before_secret)
            if secret_cancelled:
                for action, action_source, action_target in reversed(secret_followups):
                    self.queue_action_front(
                        action,
                        source=action_source,
                        target=action_target,
                    )
                player.hand.remove(minion)
                minion.zone = Zone.REMOVED
                self.resolve_queue()
                return
            self._resolve_actions_before_existing_queue(secret_followups)
            if minion not in player.hand or minion.dead:
                return
            if magnetic_target.controller != player:
                return
            if magnetic_target.dead or magnetic_target.zone != Zone.PLAY:
                return
            player.hand.remove(minion)
            current = player.get_tag(GameTag.CARDS_PLAYED_THIS_TURN, 0)
            player.set_tag(GameTag.CARDS_PLAYED_THIS_TURN, current + 1)
            from hsrl.core.actions import AttachMagnetic
            self.queue_action(AttachMagnetic(minion, magnetic_target))
            if minion.race == Race.ELEMENTAL:
                self.broadcast(ELEMENTAL_PLAYED, minion, player)
            self.broadcast(MINION_PLAYED, minion, player)
            self.resolve_queue()
            self._dispatch_trinket_event(player, "on_play", played_card=minion)
            return

        if len(player.board) >= 7:
            self.broadcast(MINION_OVERFLOW, minion, player)
            return

        queued_before_secret = len(self._action_queue)
        secret_cancelled = self.trigger_secret_event(
            player,
            BEFORE_MINION_PLAYED,
            minion=minion,
        )
        secret_followups = self._extract_queued_actions_since(queued_before_secret)
        if secret_cancelled:
            for action, action_source, action_target in reversed(secret_followups):
                self.queue_action_front(
                    action,
                    source=action_source,
                    target=action_target,
                )
            player.hand.remove(minion)
            minion.zone = Zone.REMOVED
            self.resolve_queue()
            return
        self._resolve_actions_before_existing_queue(secret_followups)
        if minion not in player.hand or minion.dead:
            return

        # Remove from hand
        player.hand.remove(minion)

        # Increment cards played this turn counter
        current = player.get_tag(GameTag.CARDS_PLAYED_THIS_TURN, 0)
        player.set_tag(GameTag.CARDS_PLAYED_THIS_TURN, current + 1)

        # Summon to board
        self.summon(player, minion, position=position, played=True, immediate=True)

        # Auto-golden check (Gold-plated Compass trinket)
        next_golden = player.get_tag(GameTag.NEXT_PURCHASE_GOLDEN, 0)
        if next_golden > 0 and not minion.is_golden:
            player.set_tag(GameTag.NEXT_PURCHASE_GOLDEN, next_golden - 1)
            minion.set_tag(GameTag.GOLDEN, True)

        # Trigger battlecry
        bc = minion.battlecry
        if bc:
            times = 2 if self._battlecries_are_doubled(player) else 1
            battlecry_actions = []
            for _ in range(times):
                if isinstance(bc, (list, tuple)):
                    for action in bc:
                        if action is not None:
                            battlecry_actions.append(action)
                else:
                    battlecry_actions.append(bc)
            for action in reversed(battlecry_actions):
                self.queue_action_front(action, source=minion)
            self.broadcast(BATTLECRY_TRIGGER, minion, player)
        self.resolve_queue()

        # Trigger trinket on_play effects (whenever you play a card)
        self._dispatch_trinket_event(player, "on_play", played_card=minion)

        # Check for triple reward (if golden)
        if minion.is_golden:
            self._grant_triple_reward(player, minion)

        # Check for triple formation
        self._check_for_triple(player, minion)

    def _check_for_triple(self, player: Player, entity) -> None:
        """After a minion enters hand or board, check if a triple is formed.

        Counts non-golden copies of the same card_id across hand and board.
        When 3 are found, triggers _combine_triple.

        Special case: Elemental of Surprise (BG26_175) can triple with any
        Elemental as a substitute for one copy.
        """
        card_id = entity.get_tag(GameTag.CARD_ID)
        if not card_id:
            return
        if entity.is_golden:
            return
        # Only pool minions can triple; Blood Gems, spells, and tokens cannot.
        if entity.get_tag(GameTag.CARDTYPE) != CardType.MINION:
            return

        copies = []
        for m in player.hand + player.board:
            if m.uuid == entity.uuid:
                continue
            if m.is_golden:
                continue
            if m.get_tag(GameTag.CARD_ID) == card_id:
                copies.append(m)

        need_copies = 1 if (player.get_tag(GameTag.PIRATES_NEED_2_COPIES) and
                            entity.race == Race.PIRATE) else 2

        if len(copies) >= need_copies:
            self._combine_triple(player, [entity] + copies[:need_copies])
            return

        # Elemental of Surprise: can triple with any Elemental as substitute
        if card_id == "BG26_175" and len(copies) == 1:
            # Have 2x Elemental of Surprise, need 1 more Elemental
            for m in player.hand + player.board:
                if m.uuid == entity.uuid or m in copies:
                    continue
                if m.is_golden:
                    continue
                if m.race == Race.ELEMENTAL and m.get_tag(GameTag.CARDTYPE) == CardType.MINION:
                    copies.append(m)
                    break
            if len(copies) >= 2:
                self._combine_triple(player, [entity] + copies[:2])

        elif card_id != "BG26_175" and entity.race == Race.ELEMENTAL and len(copies) == 1:
            # Have 2x of this Elemental, check for Elemental of Surprise as 3rd
            for m in player.hand + player.board:
                if m.uuid == entity.uuid or m in copies:
                    continue
                if m.is_golden:
                    continue
                if m.get_tag(GameTag.CARD_ID) == "BG26_175":
                    copies.append(m)
                    break
            if len(copies) >= 2:
                self._combine_triple(player, [entity] + copies[:2])

    def _combine_triple(self, player: Player,
                        copies: List["Minion"]) -> None:
        """Combine 3 identical non-golden minions into one golden version.

        1. Remove all 3 copies from their zones → Zone.SETASIDE
        2. Create golden version with doubled base stats
        3. Merge all buffs from the 3 source copies
        4. Set TRIPLE_REWARD_TIER = min(tier+1, 6)
        5. Add golden to hand
        """
        if len(copies) != 3:
            return

        card_id = copies[0].get_tag(GameTag.CARD_ID)
        tier = copies[0].tech_level

        # 1. Remove all 3 copies from their zones
        for m in copies:
            if m in player.hand:
                player.hand.remove(m)
            elif m in player.board:
                self.remove_from_board(m)
                if m in player.graveyard:
                    player.graveyard.remove(m)
            m.zone = Zone.SETASIDE
            m.set_tag(GameTag.ZONE_POSITION, 0)

        # 2. Create golden version from card database
        golden = self.create_minion(card_id)
        golden.controller = player

        golden.set_tag(GameTag.GOLDEN, True)
        base_atk = golden.get_tag(GameTag.BASE_ATK, 0)
        base_health = golden.get_tag(GameTag.BASE_HEALTH, 0)
        golden.set_tag(GameTag.BASE_ATK, base_atk * 2)
        golden.set_tag(GameTag.BASE_HEALTH, base_health * 2)
        golden.set_tag(GameTag.HEALTH, golden.max_health)

        # 3. Merge all buffs from the 3 source copies
        for m in copies:
            for buff in m._buffs:
                golden.add_buff(buff)

        # 4. Set triple reward tier
        reward_tier = min(tier + 1, 6)
        golden.set_tag(GameTag.TRIPLE_REWARD_TIER, reward_tier)

        # 5. Add golden to hand
        self.add_to_hand(player, golden, check_triple=False)

        self.broadcast(TRIPLE_COMBINED, player, golden, copies)
        # Track triple for POMDP features
        self.track_triple(player, tier)

    def _grant_triple_reward(self, player: Player, golden) -> None:
        """Grant a Triple Reward Discover when a golden minion is played.

        Normally discovers a minion from the reward tier (tier+1 of original).
        If TRIPLE_REWARD_IS_PRIZE is set (Corrupted Tome), discovers a Prize instead.
        """
        reward_tier = golden.get_tag(GameTag.TRIPLE_REWARD_TIER,
                                     golden.tech_level + 1)
        golden.set_tag(GameTag.TRIPLE_REWARD_TIER, 0)

        if player.get_tag(GameTag.TRIPLE_REWARD_IS_PRIZE, False):
            from hsrl.core.actions import DiscoverPrize
            reward = DiscoverPrize(player)
        else:
            from hsrl.core.actions import DiscoverMinion
            reward = DiscoverMinion(player, max_tier=reward_tier)

        self.queue_action(reward)
        self.resolve_queue()

        self.broadcast(TRIPLE_REWARD_DISCOVERED, player, golden, reward_tier)

    def remove_from_board(self, minion: Minion) -> None:
        """Remove a minion from its controller's board."""
        player = minion.controller
        if player and minion in player.board:
            player.board.remove(minion)
            self._update_zone_positions(player.board)
        minion.zone = Zone.GRAVEYARD

    def _update_zone_positions(self, board: List[Minion]) -> None:
        for i, m in enumerate(board):
            m.set_tag(GameTag.ZONE_POSITION, i)

    def _normalize_tavern(self, player: Player) -> None:
        """Keep tavern entities coherent after refresh/buy/listener mutations."""
        for index, entity in enumerate(player.tavern):
            entity.controller = player
            entity.zone = Zone.TAVERN
            entity.set_tag(GameTag.ZONE_POSITION, index)

    def _normalize_all_taverns(self) -> None:
        for player in self.players:
            self._normalize_tavern(player)

    # ── Death processing ──

    _MAX_DEATH_WAVES = 200  # allow long legal death chains; action cap catches loops
    _MAX_ACTIONS_PER_RESOLVE = 5000  # prevent infinite action loops
    _MAX_AUTO_PENDING_TARGET_RESOLVES = 200  # prevent infinite target-copy loops
    _MAX_EVENT_DEPTH = 200  # prevent recursive event listener stack overflows

    def _debug_player_seat(self, player: Optional[Player]) -> Optional[int]:
        if player is None:
            return None
        for index, candidate in enumerate(self.players):
            if candidate is player:
                return index + 1
        return None

    def _debug_zone_name(self, entity) -> Optional[str]:
        try:
            zone = entity.zone
        except Exception:
            zone = getattr(entity, "zone", None)
        if zone is None:
            return None
        return getattr(zone, "name", str(zone))

    def _debug_card_name(self, entity) -> Optional[str]:
        data = getattr(entity, "data", None)
        return getattr(data, "name", None) or getattr(data, "id", None)

    def _debug_card_id(self, entity) -> Optional[str]:
        data = getattr(entity, "data", None)
        fallback = getattr(data, "id", None)
        if hasattr(entity, "get_tag"):
            return entity.get_tag(GameTag.CARD_ID, fallback)
        return fallback

    def _debug_has_script(self, entity, method_name: str) -> bool:
        overrides = getattr(entity, "_script_overrides", {}) or {}
        if method_name in overrides:
            return True
        data = getattr(entity, "data", None)
        scripts = getattr(data, "scripts", None)
        return getattr(scripts, method_name, None) is not None

    def _debug_entity_snapshot(self, entity, *, include_stats: bool = True) -> Optional[dict]:
        if entity is None:
            return None
        controller = getattr(entity, "controller", None)
        snapshot = {
            "type": type(entity).__name__,
            "entity_id": getattr(entity, "entity_id", None),
            "card_id": self._debug_card_id(entity),
            "name": self._debug_card_name(entity),
            "controller_seat": self._debug_player_seat(controller),
            "zone": self._debug_zone_name(entity),
            "zone_position": getattr(entity, "zone_position", None),
            "dead": bool(getattr(entity, "dead", False)),
            "has_deathrattle": self._debug_has_script(entity, "deathrattle"),
            "has_reborn": bool(getattr(entity, "reborn", False)),
            "reborn_used": bool(
                entity.has_tag(GameTag.REBORN_USED) if hasattr(entity, "has_tag") else False
            ),
        }
        if include_stats:
            snapshot.update(
                {
                    "attack": getattr(entity, "atk", None),
                    "health": getattr(entity, "health", None),
                    "max_health": getattr(entity, "max_health", None),
                }
            )
        return snapshot

    def _debug_value(self, value: Any, depth: int = 0) -> Any:
        if value is None or isinstance(value, (str, int, float, bool)):
            return value
        if depth >= 2:
            return repr(value)[:160]
        if hasattr(value, "data") and hasattr(value, "tags"):
            return self._debug_entity_snapshot(value, include_stats=False)
        if isinstance(value, (list, tuple)):
            return [self._debug_value(item, depth + 1) for item in list(value)[:12]]
        if isinstance(value, set):
            return [self._debug_value(item, depth + 1) for item in list(value)[:12]]
        if isinstance(value, dict):
            return {
                str(key): self._debug_value(item, depth + 1)
                for key, item in list(value.items())[:12]
            }
        name = getattr(value, "name", None)
        if name is not None and hasattr(value, "value"):
            return name
        return repr(value)[:160]

    def _debug_action_snapshot(self, item) -> dict:
        if isinstance(item, tuple) and len(item) == 3:
            action, source, target = item
        else:
            action, source, target = item, None, None
        attrs = {
            key: self._debug_value(value)
            for key, value in sorted(vars(action).items())
            if not key.startswith("_")
        }
        return {
            "action": type(action).__name__,
            "source": self._debug_entity_snapshot(source, include_stats=False),
            "target": self._debug_entity_snapshot(target, include_stats=False),
            "attrs": attrs,
        }

    def _debug_queue_truncation_snapshot(
        self,
        reason: str,
        _wave: int,
        _total_actions: int,
    ) -> dict:
        pending_actions = list(self._action_queue)
        pending_targeted = list(self._pending_targeted_queue)
        dead_board_minions = []
        players = []
        for seat, player in enumerate(self.players, start=1):
            board = [
                self._debug_entity_snapshot(minion)
                for minion in list(getattr(player, "board", []) or [])
            ]
            graveyard_tail = [
                self._debug_entity_snapshot(minion, include_stats=False)
                for minion in list(getattr(player, "graveyard", []) or [])[-8:]
            ]
            for minion in list(getattr(player, "board", []) or []):
                if getattr(minion, "dead", False) and self._debug_zone_name(minion) == "PLAY":
                    dead_board_minions.append(
                        {
                            "seat": seat,
                            **self._debug_entity_snapshot(minion),
                        }
                    )
            players.append(
                {
                    "seat": seat,
                    "hero_id": self._debug_card_id(player),
                    "health": getattr(player, "health", None),
                    "board_size": len(getattr(player, "board", []) or []),
                    "hand_size": len(getattr(player, "hand", []) or []),
                    "graveyard_size": len(getattr(player, "graveyard", []) or []),
                    "board": board,
                    "graveyard_tail": graveyard_tail,
                }
            )
        return {
            "reason": reason,
            "turn": self.turn,
            "step": getattr(self.step, "name", str(self.step)),
            "state": getattr(self.state, "name", str(self.state)),
            "in_combat": bool(self.in_combat),
            "wave": _wave,
            "actions": _total_actions,
            "pending_actions": len(pending_actions),
            "pending_targeted_actions": len(pending_targeted),
            "pending_action_types": [
                type(action).__name__
                for action, _source, _target in pending_actions[:30]
            ],
            "pending_actions_detail": [
                self._debug_action_snapshot(item)
                for item in pending_actions[:20]
            ],
            "pending_targeted_detail": [
                self._debug_action_snapshot(item)
                for item in pending_targeted[:20]
            ],
            "dead_board_minions": dead_board_minions,
            "players": players,
            "combat_death_log_tail": [
                self._debug_entity_snapshot(minion, include_stats=False)
                for minion in list(self._combat_death_log)[-20:]
            ],
            "combat_summon_log_tail": [
                self._debug_entity_snapshot(minion, include_stats=False)
                for minion in list(self._combat_summon_log)[-20:]
            ],
            "combat_event_log_tail": list(self._combat_event_log[-20:]),
        }

    def _deathrattles_are_doubled(self, player: Player) -> bool:
        """Return whether this player's deathrattles currently trigger twice."""
        if player.get_tag(GameTag.DEATHRATTLE_DOUBLED, False):
            return True
        return any(
            m.zone == Zone.PLAY
            and not m.has_tag(GameTag.SILENCED)
            and m.get_tag(GameTag.DEATHRATTLE_DOUBLED, False)
            for m in player.board
        )

    def _truncate_action_queue(self, reason: str, _wave: int, _total_actions: int) -> None:
        self._queue_truncations += 1
        self._last_queue_truncation = self._debug_queue_truncation_snapshot(
            reason,
            _wave,
            _total_actions,
        )
        self._action_queue.clear()
        self._pending_targeted_queue.clear()

    def _check_deaths(self, _wave: int = 0, _total_actions: int = 0) -> None:
        """Check for deaths after each action. Process deathrattles."""
        dead_minions: List[Minion] = []
        for p in self.players:
            for m in p.board:
                if m.dead and m.zone == Zone.PLAY:
                    dead_minions.append(m)

        if not dead_minions:
            return

        if _wave > self._MAX_DEATH_WAVES:
            self._truncate_action_queue("max_death_waves", _wave, _total_actions)
            return
        if _total_actions >= self._MAX_ACTIONS_PER_RESOLVE:
            self._truncate_action_queue("max_actions_during_death_check", _wave, _total_actions)
            return

        death_positions = {m: m.zone_position for m in dead_minions}
        avenge_boards = {
            p: tuple(p.board)
            for p in self.players
        }
        deathrattle_doubled = {
            p: self._deathrattles_are_doubled(p)
            for p in self.players
        }

        from hsrl.core.actions import AvengeIncrement, Reborn, Summon

        # Process deaths
        dead_seen = 0
        spawned_before = 0
        death_actions = []
        for m in dead_minions:
            next_spawn_position = death_positions[m] - dead_seen + spawned_before

            def _queue_death_action(action: Action) -> None:
                nonlocal next_spawn_position, spawned_before
                if isinstance(action, Summon) and action.player is m.controller:
                    if action.position is None:
                        action.position = next_spawn_position
                    next_spawn_position = max(next_spawn_position, action.position + 1)
                    spawned_before += 1
                death_actions.append((action, m, None))

            self.broadcast(BEFORE_DESTROY, m)
            self.broadcast(DEATH, m)

            is_combat_death = self.in_combat
            # Log only active-combat deaths for cards that care about
            # "died this combat" state, such as Kangor's Apprentice.
            if is_combat_death:
                self._combat_death_log.append(m)

            # Trigger Reborn (spec §6: Reborn BEFORE Deathrattle)
            if m.reborn and not m.has_tag(GameTag.REBORN_USED):
                death_actions.append((Reborn(m, position=next_spawn_position), m, None))
                next_spawn_position += 1
                spawned_before += 1

            # Trigger deathrattle (spec §6: after Reborn)
            dr = m.deathrattle
            if dr:
                times = 2 if (m.controller and deathrattle_doubled.get(m.controller, False)) else 1
                for trigger_index in range(times):
                    if trigger_index > 0:
                        dr = m.deathrattle
                    if not dr:
                        continue
                    # Increment per-player deathrattle counter (Falling Sky Golem, etc.)
                    if m.controller:
                        total = m.controller.get_tag(GameTag.DEATHRATTLE_TRIGGERED, 0)
                        m.controller.set_tag(GameTag.DEATHRATTLE_TRIGGERED, total + 1)
                    self.broadcast(DEATHRATTLE_TRIGGER, m)
                    if isinstance(dr, (list, tuple)):
                        for action in dr:
                            _queue_death_action(action)
                    else:
                        _queue_death_action(dr)

            # Increment Avenge counters for friendly minions
            if m.controller:
                death_actions.append(
                    (
                        AvengeIncrement(
                            m.controller,
                            eligible_minions=avenge_boards.get(m.controller, ()),
                        ),
                        m,
                        None,
                    )
                )
                if is_combat_death:
                    self._dispatch_trinket_event(
                        m.controller,
                        "on_friendly_death_combat",
                        immediate=True,
                        dead_minion=m,
                    )

            self.remove_from_board(m)
            if m.controller:
                m.controller.graveyard.append(m)
            dead_seen += 1

        for action, source, target in reversed(death_actions):
            self.queue_action_front(action, source=source, target=target)

        self._resolve_queue(_wave + 1, _total_actions)

    def _resolve_queue(self, _wave: int = 0, _total_actions: int = 0) -> None:
        """Process queued actions. _wave tracks death processing depth.

        Stops mid-queue if a TargetedAction pauses awaiting target selection.
        """
        depth = getattr(self, "_resolving_queue_depth", 0)
        self._resolving_queue_depth = depth + 1
        try:
            while self._action_queue:
                if _total_actions >= self._MAX_ACTIONS_PER_RESOLVE:
                    self._truncate_action_queue("max_actions_per_resolve", _wave, _total_actions)
                    return
                action, source, target = self._action_queue.pop(0)
                action.trigger(source, self, target)
                _total_actions += 1
                # TargetedAction may pause the queue (recruit-phase target selection)
                if self._pending_targeted_queue:
                    return
                # Discover/choose actions pause the queue until the choice is made.
                if self._pending_choice is not None:
                    return
                self._check_deaths(_wave, _total_actions)
        finally:
            self._resolving_queue_depth = depth

    def resolve_queue(self) -> None:
        """Public entry point — process all queued actions.
        Auto-resolves pending discover choices unless disabled by RL env.
        Leaves pending target choices paused until the caller resolves them.
        """
        if self._pending_targeted_queue:
            self._normalize_all_taverns()
            return
        try:
            self._resolve_queue(0)
            if self._auto_resolve_choices and self._pending_choice is not None:
                import random
                self.resolve_pending_choice(self.rng.randrange(len(self._pending_choice.options)))
            if not self._pending_targeted_queue and self._pending_choice is None:
                self._check_deaths(0)
        finally:
            self._normalize_all_taverns()

    def has_pending_target(self) -> bool:
        """Check if a TargetedAction is awaiting target selection."""
        return len(self._pending_targeted_queue) > 0

    def get_pending_target_domain(self) -> str:
        """Return the target domain ('board' or 'tavern') for the pending action."""
        if not self._pending_targeted_queue:
            return "board"
        return getattr(self._pending_targeted_queue[0], 'target_domain', 'board')

    def get_pending_target_candidates(self) -> list:
        """Return the list of valid target entities for the pending targeted action."""
        if not self._pending_targeted_queue:
            return []
        return self._pending_targeted_queue[0].candidates

    def resolve_pending_target(self, target_index: int) -> bool:
        """Select a target for the front-of-queue TargetedAction.
        Returns True if more targets remain (sequential multi-target support).

        target_index: index into the candidates list (0-based).
        """
        if not self._pending_targeted_queue:
            return False
        action = self._pending_targeted_queue.pop(0)
        candidates = action.candidates
        if 0 <= target_index < len(candidates):
            action.target = candidates[target_index]
        elif candidates:
            import random
            action.target = self.rng.choice(candidates)
        else:
            return len(self._pending_targeted_queue) > 0
        # Re-queue the TargetedAction at the front so target resolution resumes
        # the interrupted effect before later follow-ups, such as spell-cast
        # markers queued by play_spell().
        self.queue_action_front(action, source=getattr(action, "_source", None))
        self.resolve_queue()
        return len(self._pending_targeted_queue) > 0

    def auto_resolve_pending_target(self) -> None:
        """Auto-resolve the pending TargetedAction with a random valid target.

        Used by heuristic auto-play which has no target preference.
        If there are no valid targets, the pending action is discarded.
        Works for sequential multi-target: drains the entire queue.
        """
        resolved = 0
        while self._pending_targeted_queue:
            if resolved >= self._MAX_AUTO_PENDING_TARGET_RESOLVES:
                self._truncate_action_queue(
                    "max_auto_pending_target_resolves",
                    0,
                    resolved,
                )
                return
            action = self._pending_targeted_queue.pop(0)
            candidates = action.candidates
            resolved += 1
            if candidates:
                action.target = self.rng.choice(candidates)
                self.queue_action_front(action, source=getattr(action, "_source", None))
                self.resolve_queue()

    def start_game(self) -> None:
        self.state = State.RUNNING
        self.turn = 1
        # Trigger hero on_summon scripts (for passive hero powers that register listeners)
        for p in self.players:
            if p.data.scripts:
                fn = getattr(p.data.scripts, "on_summon", None)
                if fn and callable(fn):
                    fn(p, self)
        # Apply anomaly before starting recruit phase
        self._apply_anomaly()
        # Select active tribes (5 of 10, unless anomaly overrides)
        self._select_active_tribes()
        # Assign buddies if buddy anomaly is active
        anomaly = self.active_anomaly
        buddies_enabled = (
            anomaly is not None and not isinstance(anomaly, bool) and
            (anomaly.has_tag(GameTag.BUDDIES_ENABLED) or
             any(hasattr(anomaly, a) and getattr(anomaly, a)
                 for a in ['_buddy_discover_on_buy', '_buddy_third_button',
                           '_buddies_all_types', '_quest_for_buddy',
                           '_buddy_cost_per_buy', '_buddy_cost_reduction']))
        )
        if buddies_enabled:
            self._assign_buddies()
        self._start_recruit_phase()

    def _apply_anomaly(self) -> None:
        """Apply a random anomaly at game start (if any are registered).

        Anomaly modifies global game rules. Pick one at random from card_db
        and trigger its on_apply script.
        Only anomalies with non-DEFERRED scripts are eligible.
        """
        if self.active_anomaly is not None:
            return

        from hsrl.core.anomaly import Anomaly

        available_ids = []
        for cid, data in self.card_db._cards.items():
            if data.cardtype != CardType.ANOMALY:
                continue
            if cid.startswith("EXAMPLE"):
                continue
            if "BGDUO" in cid:
                continue
            # Skip DEFERRED anomalies (no functional script)
            if data.scripts is None:
                continue
            doc = (data.scripts.__doc__ or "").lower()
            if "deferred" in doc:
                continue
            available_ids.append(cid)

        if not available_ids:
            return

        available_ids.sort()
        anomaly_id = self.rng.choice(available_ids)
        anomaly_data = self.card_db.get(anomaly_id)
        anomaly = Anomaly(anomaly_data, game=self)
        self.active_anomaly = anomaly

        # Trigger on_apply script
        if anomaly.data.scripts:
            apply_fn = getattr(anomaly.data.scripts, "on_apply", None)
            if apply_fn and callable(apply_fn):
                result = apply_fn(anomaly, self)
                if result:
                    if isinstance(result, (list, tuple)):
                        for action in result:
                            self.queue_action(action, source=anomaly)
                    else:
                        self.queue_action(result, source=anomaly)
                    self.resolve_queue()

        self.broadcast("ANOMALY_APPLIED", anomaly_id)


    def _select_active_tribes(self) -> None:
        """Randomly select 5 of 10 playable tribes."""
        from hsrl.core.enums import Race
        anomaly = self.active_anomaly
        if anomaly is not None and not isinstance(anomaly, bool):
            t = getattr(anomaly, "_single_tribe", None)
            if t is not None:
                self.active_tribes = {t}
                return
            tf = getattr(anomaly, "_tribe_filters", None)
            if tf is not None:
                self.active_tribes = set(tf)
                return
        playable = [Race.BEAST, Race.DEMON, Race.DRAGON, Race.ELEMENTAL,
                     Race.MECH, Race.MURLOC, Race.NAGA, Race.PIRATE,
                     Race.QUILBOAR, Race.UNDEAD]
        self.active_tribes = set(self.rng.sample(playable, 5))

        # Prune minion pool to only active tribes + neutrals
        if self.minion_pool is not None:
            allowed = self.active_tribes | {Race.ALL, Race.NONE, Race.INVALID}
            for tier, cards in list(self.minion_pool._pools.items()):
                self.minion_pool._pools[tier] = [
                    cid for cid in cards
                    if self.minion_pool._matches_race(cid, allowed)
                ]

    # ── Trinket offering ─────────────────────────────────────────────────────

    # Cached tribe → trinket-id list. Built lazily from card_db when needed.
    _trinket_tribe_index: Optional[Dict[str, List[str]]] = None

    # Cached trinket type pools (lesser/greater). Loaded from pool_trinket_texts.json.
    _trinket_lesser_ids: Optional[set] = None
    _trinket_greater_ids: Optional[set] = None

    @classmethod
    def _load_trinket_type_pools(cls) -> None:
        """Load trinket type classification from pool_trinket_texts.json.

        Populates _trinket_lesser_ids and _trinket_greater_ids class caches.
        Called lazily on first _offer_trinkets() invocation.
        """
        if cls._trinket_lesser_ids is not None:
            return
        import json
        import os
        pool_path = os.path.join(os.path.dirname(__file__), "..", "..", "data",
                                 "pool_trinket_texts.json")
        lesser, greater = set(), set()
        try:
            with open(pool_path, encoding="utf-8") as f:
                data = json.load(f)
            for cid, entry in data.items():
                ttype = entry.get("trinket_type", "")
                if ttype == "lesser":
                    lesser.add(cid)
                elif ttype == "greater":
                    greater.add(cid)
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        cls._trinket_lesser_ids = lesser
        cls._trinket_greater_ids = greater

    @classmethod
    def _get_trinket_tribe_index(cls, card_db) -> Dict[str, List[str]]:
        """Build (or return cached) index: tribe_name → [trinket_id, ...].

        Tribe detection uses card name, card text, and script source references.
        Returns a dict with tribe keys plus a ``None`` key for neutral trinkets.
        """
        if cls._trinket_tribe_index is not None:
            return cls._trinket_tribe_index

        import re
        import inspect

        _RACE_KEYWORDS = {
            "BEAST":      r"\b(?:beast|wolf|raptor|bear|savannah|monkey|beetle|rat|hyena|spider|serpent|saurolisk|dragonhawk|carrion)\b",
            "MECH":       r"\b(?:mech|automaton|bot|tron|drill|cog|scrap|magnet|ironforge|annoy|micro|replicating|electrode)\b",
            "MURLOC":     r"\b(?:murloc|fin|mrrgl|primalfin|coldlight|murkeye)\b",
            "DEMON":      r"\b(?:demon|wrath|fel|void|soul|imp|dread|infernal|abyssal|doom|jaraxxus)\b",
            "DRAGON":     r"\b(?:dragon|whelp|draconic|ember|twilight|onyxia|kalecgos|ysera|nozdormu|azure|malygos|aspect)\b",
            "PIRATE":     r"\b(?:pirate|booty|cannon|ship|southsea|skycap|swashbuckler|buccaneer|hozen|plunder|admiral|bilgewater)\b",
            "ELEMENTAL":  r"\b(?:elemental|fire|water|frost|earth|magma|storm|elementium|igneous)\b",
            "QUILBOAR":   r"\b(?:quilboar|blood.gem|bristleback|gem|bristlemane|razorfen|boar|quill)\b",
            "NAGA":       r"\b(?:naga|spellcraft|spell|coilfang|azshara|tidal|lurker|scales)\b",
            "UNDEAD":     r"\b(?:undead|deathrattle|skeleton|ghoul|lich|banshee|cadaver|grave|mummy|necromancer)\b",
        }
        _RACE_NAMES = set(Race.__members__) - {"NONE", "INVALID", "ALL"}

        tribe_map: Dict[str, List[str]] = {t: [] for t in _RACE_KEYWORDS}
        neutral: List[str] = []

        for cid, data in card_db._cards.items():
            if data.cardtype != CardType.TRINKET or cid.startswith("EXAMPLE"):
                continue

            name = (data.name or "").lower()
            text = (data.text or "").lower()
            combined = name + " " + text

            # Try card text first
            matched = None
            for tribe, pattern in _RACE_KEYWORDS.items():
                if re.search(pattern, combined):
                    matched = tribe
                    break

            # Fall back to script source scanning
            if matched is None and data.scripts is not None:
                try:
                    src = inspect.getsource(data.scripts)
                    src_upper = src.upper()
                    for race_name in _RACE_NAMES:
                        if race_name in src_upper:
                            matched = race_name
                            break
                except (TypeError, OSError):
                    pass

            if matched:
                tribe_map[matched].append(cid)
            else:
                neutral.append(cid)

        tribe_map[None] = neutral  # type: ignore[index]
        cls._trinket_tribe_index = tribe_map
        return tribe_map

    @staticmethod
    def _detect_dominant_tribe(player: Player) -> Optional[str]:
        """Return the most common race name on the player's board.
        Ties are broken by total stats (atk+hp). Returns None for empty board.
        """
        from collections import Counter
        board = player.get_board_minions()
        if not board:
            return None
        race_counts: Dict[str, List[Minion]] = {}
        for m in board:
            r = m.race
            rname = r.name if hasattr(r, "name") else str(r)
            if rname in ("NONE", "INVALID", "ALL"):
                continue
            race_counts.setdefault(rname, []).append(m)
        if not race_counts:
            return None
        # Pick the race with the most minions; tie-break by total stats
        def _key(item):
            rname, minions = item
            return (len(minions), sum(m.atk + m.health for m in minions))
        return max(race_counts.items(), key=_key)[0]

    def _get_trinket_cost(self, card_id: str) -> int:
        """Return the gold cost of a trinket, or 99 if unknown."""
        data = self.card_db.get(card_id)
        return data.tags.get(GameTag.COST, 3) if data else 99

    def _score_trinket_for_player(self, card_id: str, player: Player) -> float:
        """Score a trinket for a player. Higher = better fit."""
        cost = self._get_trinket_cost(card_id)
        if cost >= 99:
            return -100.0
        dominant = self._detect_dominant_tribe(player)
        index = self._get_trinket_tribe_index(self.card_db)

        score = 0.0

        # Tribe match
        if dominant and card_id in index.get(dominant, []):  # type: ignore[operator]
            score += 15.0
        elif any(card_id in index.get(t, []) for t in index if t is not None):  # type: ignore[operator]
            # Matches some tribe but not the dominant one
            score -= 5.0
        # else: neutral → no penalty, no bonus

        # Cost efficiency (cheaper = more gold for minions)
        if cost == 0:
            score += 10.0
        elif cost <= 2:
            score += 5.0
        elif cost >= 5:
            score -= 5.0

        # Prefer trinkets the player can actually afford
        if player.gold < cost:
            score -= 20.0

        return score

    def _offer_trinkets(self, player: Player) -> None:
        """Offer 4 trinkets on Turn 6 (Lesser) and Turn 9 (Greater).

        Selection is biased toward the player's dominant board tribe. At least
        one offered trinket costs ≤ 2 gold. Offers are stored on
        player._pending_trinket_offers for the player (or agent) to choose from.
        """
        force_lesser = player.get_tag(GameTag.NEXT_TRINKET_LESSER, False)
        trinket_slot = GameTag.TRINKET_1 if self.turn == 6 or force_lesser else GameTag.TRINKET_2
        if player.has_tag(trinket_slot) or player._pending_trinket_offers:
            return

        # ── Load trinket type pools (lazy) ──
        self._load_trinket_type_pools()
        allowed_ids = (
            self._trinket_lesser_ids if trinket_slot == GameTag.TRINKET_1
            else self._trinket_greater_ids
        )
        if force_lesser:
            player.set_tag(GameTag.NEXT_TRINKET_LESSER, False)

        # ── Build candidate pools filtered by trinket type ──
        index = self._get_trinket_tribe_index(self.card_db)
        neutral_pool: List[str] = [
            cid for cid in index.get(None, [])
            if allowed_ids is None or cid in allowed_ids
        ]
        dominant = self._detect_dominant_tribe(player)
        tribe_pool: List[str] = [
            cid for cid in index.get(dominant, [])
            if allowed_ids is None or cid in allowed_ids
        ] if dominant else []

        # ── Assemble 4 offers: bias toward dominant tribe ──
        offered: List[str] = []
        if tribe_pool:
            n_tribe = min(3, len(tribe_pool))
            offered.extend(self.rng.sample(tribe_pool, n_tribe))

        # Fill remaining slots from neutral pool
        needed = 4 - len(offered)
        if needed > 0 and neutral_pool:
            offered.extend(self.rng.sample(neutral_pool, min(needed, len(neutral_pool))))

        # If still short, pad from any filtered candidate
        if len(offered) < 4:
            all_filtered = tribe_pool + neutral_pool
            remaining = [c for c in all_filtered if c not in offered]
            needed = 4 - len(offered)
            if remaining:
                offered.extend(self.rng.sample(remaining, min(needed, len(remaining))))

        if len(offered) < 4:
            # Fallback: use all available trinkets (ignore type filter)
            all_ids = [cid for cid in index.get(None, []) + sum(
                [v for k, v in index.items() if k is not None], []
            ) if cid not in offered]
            needed = 4 - len(offered)
            if all_ids:
                offered.extend(self.rng.sample(all_ids, min(needed, len(all_ids))))

        if not offered:
            return

        # ── Ensure at least one cheap option (cost ≤ 2) ──
        has_cheap = any(self._get_trinket_cost(cid) <= 2 for cid in offered)
        if not has_cheap:
            all_candidates = tribe_pool + neutral_pool
            cheap_candidates = [
                cid for cid in all_candidates
                if cid not in offered and self._get_trinket_cost(cid) <= 2
            ]
            if cheap_candidates:
                offered.sort(key=lambda cid: self._get_trinket_cost(cid))
                offered[-1] = self.rng.choice(cheap_candidates)

        player._pending_trinket_offers = offered
        player._pending_trinket_slot = trinket_slot
        self.broadcast("TRINKETS_OFFERED", player, offered)

    def buy_trinket(self, player: Player, offer_index: int) -> bool:
        """Purchase a trinket from the player's pending offers.

        Args:
            player: The player making the purchase.
            offer_index: 0-based index into player._pending_trinket_offers.

        Returns:
            True if the purchase succeeded, False otherwise.
        """
        from hsrl.core.trinket import Trinket
        from hsrl.core.actions import SpendGold

        if not player._pending_trinket_offers:
            return False
        if offer_index < 0 or offer_index >= len(player._pending_trinket_offers):
            return False

        trinket_slot = getattr(player, "_pending_trinket_slot", None)
        if trinket_slot is None:
            trinket_slot = GameTag.TRINKET_1 if self.turn == 6 else GameTag.TRINKET_2
        if player.has_tag(trinket_slot):
            return False

        chosen_id = player._pending_trinket_offers[offer_index]
        trinket_data = self.card_db.get(chosen_id)
        if trinket_data is None:
            return False

        cost = trinket_data.tags.get(GameTag.COST, 3) if trinket_data.tags else 3
        if player.gold < cost:
            return False

        trinket = Trinket(trinket_data, game=self)
        trinket.controller = player
        self.queue_action(SpendGold(player, cost))
        player.trinkets.append(trinket)
        player.set_tag(trinket_slot, True)
        player._pending_trinket_offers = []
        player._pending_trinket_slot = None

        # Trigger on_summon and queue returned actions
        if trinket_data.scripts:
            fn = getattr(trinket_data.scripts, "on_summon", None)
            if fn and callable(fn):
                result = fn(trinket, self)
                if result is not None:
                    if isinstance(result, (list, tuple)):
                        for a in result:
                            self.queue_action(a, source=trinket)
                    elif isinstance(result, Action):
                        self.queue_action(result, source=trinket)

        self.broadcast("TRINKET_PURCHASED", player, chosen_id)
        self.resolve_queue()
        return True

    # ── Quest System ──────────────────────────────────────────────────────────

    def _offer_quests(self, player: Player) -> None:
        """Offer quests to a player on Turn 4.

        Player chooses from 3 quest+reward pairs.
        Each quest has a type and target; the reward is unlocked on completion.
        """
        if player.active_quest is not None:
            return

        # Collect available quests from card_db
        available_ids = [
            cid for cid, data in self.card_db._cards.items()
            if data.cardtype == CardType.QUEST
        ]
        reward_ids = [
            cid for cid, data in self.card_db._cards.items()
            if data.cardtype == CardType.REWARD
            and cid not in ("EXAMPLE_TRIPLE_REWARD",)  # Exclude triple rewards
        ]

        if not available_ids or not reward_ids:
            return

        import random
        quest_id = self.rng.choice(available_ids)
        reward_id = self.rng.choice(reward_ids)

        quest = self.card_db.create_quest(quest_id, game=self)
        quest.controller = player
        player.active_quest = quest

        reward = self.card_db.create_quest_reward(reward_id, game=self)
        reward.controller = player
        player.rewards.append(reward)
        quest.set_tag(GameTag.REWARD_UNLOCKED, reward)

        # Trigger quest on_summon for registration
        if quest.data.scripts:
            fn = getattr(quest.data.scripts, "on_summon", None)
            if fn and callable(fn):
                fn(quest, self)

        self.broadcast("QUEST_OFFERED", player, quest_id, reward_id)

    def _increment_quest_progress(self, player: Player, amount: int = 1) -> None:
        """Increment quest progress. Triggers reward unlock on completion."""
        quest = player.active_quest
        if quest is None or quest.is_complete:
            return

        completed = quest.increment_progress(amount)
        if completed:
            self.broadcast("QUEST_COMPLETED", player, quest)
            # Activate the reward's on_unlock script
            reward = quest.reward_data
            if reward is not None:
                player.set_tag(GameTag.REWARD_UNLOCKED, True)
                if reward.data.scripts:
                    unlock = getattr(reward.data.scripts, "on_unlock", None)
                    if unlock and callable(unlock):
                        result = unlock(reward, self)
                        if result:
                            if isinstance(result, (list, tuple)):
                                for action in result:
                                    self.queue_action(action, source=reward)
                            else:
                                self.queue_action(result, source=reward)
                    # Register on_summon for reward if it has one
                    on_summon = getattr(reward.data.scripts, "on_summon", None)
                    if on_summon and callable(on_summon):
                        on_summon(reward, self)
                self.resolve_queue()

    def _start_recruit_phase(self) -> None:
        self.step = Step.RECRUIT
        # Process turn-scheduled callbacks and deferred actions
        self.process_deferred_actions()
        self.broadcast(RECRUIT_BEGIN, self.turn)
        self.broadcast("TURN_BEGIN", self.turn)
        for p in self.players:
            if not p.is_alive:
                continue
            # Dispatch trinket on_turn_begin (for every-N-turns counters)
            self._dispatch_trinket_event(p, "on_turn_begin")
            # Reset hero power usage
            p.set_tag(GameTag.HERO_POWER_USED, False)
            p.set_tag(GameTag.SECONDARY_HERO_POWER_USED, False)
            # Anomaly: all heroes are Nguyen — discover a hero power each turn
            anomaly = self.active_anomaly
            if (anomaly is not None and not isinstance(anomaly, bool)
                    and getattr(anomaly, '_all_heroes_nguyen', False)):
                from hsrl.core.actions import DiscoverSpell
                self.queue_action(DiscoverSpell(p))
            # Reset turn-level tracking counters
            p.set_tag(GameTag.GOLD_SPENT_THIS_TURN, 0)
            p.set_tag(GameTag.TAVERN_SPELLS_CAST_THIS_TURN, 0)
            p.set_tag(GameTag.TEMP_TAVERN_SPELL_ATK_BONUS, 0)
            p.set_tag(GameTag.TEMP_TAVERN_SPELL_HEALTH_BONUS, 0)
            p.set_tag(GameTag.BATTLECRUISER_FREE_UPGRADES_USED, 0)
            p.set_tag(GameTag.CARDS_PLAYED_THIS_TURN, 0)
            p.clear_tag(GameTag.TRINKET_OFFERED)  # Reset trinket offered flag each turn
            # Offer trinkets on Turn 6 and Turn 9
            if self.turn in (6, 9):
                self._offer_trinkets(p)
            # Offer quests on Turn 4
            if self.turn == 4:
                self._offer_quests(p)
            # Increment turns-in-hand for all minions in hand
            for m in p.hand:
                current = m.get_tag(GameTag.TURNS_IN_HAND, 0)
                m.set_tag(GameTag.TURNS_IN_HAND, current + 1)
                locked = m.get_tag(GameTag.LOCKED_IN_HAND_TURNS, 0)
                if locked > 0:
                    m.set_tag(GameTag.LOCKED_IN_HAND_TURNS, locked - 1)
            # Gain gold (3 on turn 1, +1 each turn, max 10)
            gold_gained = min(3 + self.turn - 1, 10)
            # Set max gold cap for this turn (base: min(3+turn-1, 10),
            # may be increased by hero powers, trinkets, spells).
            max_gold_bonus = p.get_tag(GameTag.MAX_GOLD_BONUS, 0)
            p.set_tag(GameTag.MAX_GOLD, gold_gained + max_gold_bonus)
            # Anomaly override: set specific starting gold (Curse of Aggramar)
            if (self.turn == 1
                    and self.active_anomaly is not None
                    and not isinstance(self.active_anomaly, bool)):
                override = getattr(self.active_anomaly, '_start_gold', None)
                if override is not None:
                    gold_gained = override
            # Gold carryover: unspent gold carries to next turn (BG27_Anomaly_002)
            if (self.active_anomaly is not None
                    and hasattr(self.active_anomaly, '_gold_carryover')):
                unspent = p.get_tag(GameTag.GOLD, 0)
                gold_gained += unspent
                if unspent >= 5:
                    gold_gained += 1  # bonus for keeping 5+
            p.set_tag(GameTag.GOLD, gold_gained)
            # Reduce tavern upgrade cost by 1 each turn after the first
            # (skip turn 1 — the initial cost of 5 is already correct)
            if self.turn > 1:
                current_cost = p.get_tag(GameTag.TAVERN_UPGRADE_COST, 0)
                if current_cost > 0:
                    p.set_tag(GameTag.TAVERN_UPGRADE_COST, current_cost - 1)

        # ── Trigger Start of Turn effects ──
        self._trigger_start_of_turn()
        self.resolve_queue()

        # ── Generate Spellcraft spells ──
        self._generate_spellcraft_spells()
        self.resolve_queue()

        # ── Auto-refresh tavern (preserves frozen minions) ──
        for p in self.players:
            if p.is_alive and self.minion_pool is not None:
                self.refresh_tavern(p, preserve_frozen=True)
        self.resolve_queue()

    def end_recruit_phase(self) -> None:
        # ── Trigger End of Turn effects BEFORE combat ──
        self._trigger_end_of_turn()
        self.resolve_queue()
        # ── Clear "this turn only" temporary buffs from minions ──
        self._clear_temporary_buffs()
        # ── Clear "until next turn" temporary deathrattles ──
        self._clear_temporary_deathrattles()
        # ── Clear unused Spellcraft spells from hand ──
        self._cleanup_spellcraft_spells()
        self.broadcast("TURN_END", self.turn)
        self.broadcast(RECRUIT_END, self.turn)
        self._start_combat_phase()

    def _clear_temporary_buffs(self) -> None:
        """Remove temporary (this-turn-only or this-combat-only) buffs from all minions."""
        for p in self.players:
            for m in p.board:
                if not m.dead:
                    m._buffs = [b for b in m._buffs
                                if not getattr(b, 'temporary', False)]

    def _clear_temporary_deathrattles(self) -> None:
        """Remove temporary deathrattles (from Spellcraft effects like Crab Mount)."""
        for p in self.players:
            if not p.is_alive:
                continue
            for m in p.board:
                if not m.dead and m.get_tag(GameTag.TEMPORARY_DEATHRATTLE):
                    m._script_overrides.pop("deathrattle", None)
                    m.set_tag(GameTag.TEMPORARY_DEATHRATTLE, False)

    def _pair_combat_players(self, alive: list) -> list:
        """Pair alive players for combat, avoiding recent rematches when possible.

        Returns list of (player, opponent) tuples. If odd, one player faces
        a ghost (None opponent + ghost board).
        """
        import random
        # Track opponent history (last 2 opponents per player)
        if not hasattr(self, '_opponent_history'):
            self._opponent_history: dict = {p: [] for p in self.players}

        paired = set()
        pairs = []

        # Greedy pairing: for each unpaired player, find best available opponent
        unpaired = list(alive)
        self.rng.shuffle(unpaired)

        while len(unpaired) >= 2:
            p1 = unpaired[0]
            best = None
            for p2 in unpaired[1:]:
                if p2 in self._opponent_history.get(p1, []):
                    continue  # recent rematch — try to avoid
                best = p2
                break
            if best is None:
                best = unpaired[1]  # fallback: forced rematch

            pairs.append((p1, best))
            self._opponent_history.setdefault(p1, []).append(best)
            self._opponent_history.setdefault(best, []).append(p1)
            # Keep only last 2 opponents in history
            if len(self._opponent_history[p1]) > 2:
                self._opponent_history[p1] = self._opponent_history[p1][-2:]
            if len(self._opponent_history[best]) > 2:
                self._opponent_history[best] = self._opponent_history[best][-2:]
            unpaired.remove(p1)
            unpaired.remove(best)

        if unpaired:
            # Odd player — faces ghost
            ghost_player = unpaired[0]
            pairs.append((ghost_player, None))

        return pairs

    def _build_ghost_board(self, player: Player) -> list:
        """Build a ghost opponent board for the unpaired player.

        Uses the last board of a dead player, or a copy of a random alive
        player's board (excluding the current player).
        """
        import random
        # Prefer dead players' boards
        dead = [p for p in self.players if not p.is_alive]
        for dp in dead:
            ghost_board = getattr(dp, 'last_combat_board', None)
            if ghost_board:
                return [self._snapshot_minion_for_combat(m) for m in ghost_board
                        if not m.dead]

        # Fallback: copy a random alive player's board
        candidates = [p for p in self.players if p.is_alive and p is not player]
        if candidates:
            donor = self.rng.choice(candidates)
            return [self._snapshot_minion_for_combat(m)
                    for m in donor.board if not m.dead]

        # Last resort: empty
        return []

    def _start_combat_phase(self) -> None:
        self.step = Step.COMBAT
        self.broadcast(COMBAT_BEGIN, self.turn)

        alive_players = [p for p in self.players if p.is_alive]
        self._combat_pairs = []
        combat_phase_death_log = []
        combat_phase_summon_log = []

        # Snapshot each player's board BEFORE combat clones
        for p in self.players:
            if p.is_alive:
                p.last_combat_board = [m for m in p.board if not m.dead]

        pairs = self._pair_combat_players(alive_players)

        for p1, p2 in pairs:
            if p2 is not None:
                self._combat_pairs.append((p1, p2))
                self._combat_pairs.append((p2, p1))
                self._run_combat(p1, p2)
                combat_phase_death_log.extend(self._combat_death_log)
                combat_phase_summon_log.extend(self._combat_summon_log)
            else:
                # Ghost combat
                ghost_board = self._build_ghost_board(p1)
                self._combat_pairs.append((p1, None))
                self._run_ghost_combat(p1, ghost_board)
                combat_phase_death_log.extend(self._combat_death_log)
                combat_phase_summon_log.extend(self._combat_summon_log)

        self._combat_death_log = combat_phase_death_log
        self._combat_summon_log = combat_phase_summon_log
        self._end_combat_phase()

    def _run_ghost_combat(self, player: Player, ghost_board: list) -> None:
        """Run combat between a player and a ghost opponent.

        The ghost board fights normally but the ghost "player" takes no damage.
        Player deals damage to the ghost and takes damage from surviving
        ghost minions.
        """
        self._combat_death_log = []
        self._combat_summon_log = []
        if not ghost_board:
            # Empty ghost — player wins, no damage dealt or taken
            player.last_opponent_board = []
            return

        self.in_combat = True

        # Save original board
        original_board = list(player.board)

        # Replace with combat clones
        player.board = [self._snapshot_minion_for_combat(m) for m in original_board]

        board_player = player.get_board_minions()
        previous_ghost_combat_boards = self._current_ghost_combat_boards
        ghost_combat_boards = dict(previous_ghost_combat_boards)
        ghost_combat_boards[player] = ghost_board
        for ghost_minion in ghost_board:
            ghost_combat_boards[getattr(ghost_minion, "controller", None)] = board_player
        self._current_ghost_combat_boards = ghost_combat_boards
        for m in board_player + ghost_board:
            m.reset_combat_state()

        # Start of Combat for player only
        self._trigger_start_of_combat(board_player, player)
        self.resolve_queue()

        # Determine first attacker
        if len(board_player) > len(ghost_board):
            attacker_side, defender_side = board_player, ghost_board
        elif len(ghost_board) > len(board_player):
            attacker_side, defender_side = ghost_board, board_player
        else:
            if self.rng.choice([True, False]):
                attacker_side, defender_side = board_player, ghost_board
            else:
                attacker_side, defender_side = ghost_board, board_player

        # Combat loop
        for _ in range(1000):
            attacker = self._get_next_attacker(attacker_side)
            if attacker is None:
                break
            target = self._choose_attack_target(defender_side)
            if target is None:
                break

            from hsrl.core.actions import Attack
            self.queue_action(Attack(attacker, target))
            self.resolve_queue()

            attacker_side, defender_side = defender_side, attacker_side

            living_player = [m for m in board_player if not m.dead]
            living_ghost = [m for m in ghost_board if not m.dead]
            if not living_player or not living_ghost:
                break

        living_player = [m for m in board_player if not m.dead]

        # Damage: ghost survivors deal damage to player
        damage = 0
        for m in ghost_board:
            if not m.dead:
                damage += m.tech_level
        # Apply damage cap
        cap = self._get_damage_cap()
        if cap is not None:
            damage = min(damage, cap)

        if damage > 0:
            self._deal_player_damage(player, damage)

        player.last_opponent_board = [m for m in ghost_board if not m.dead]

        self._discard_state_for_entities(
            board_player + ghost_board + self._combat_death_log + self._combat_summon_log,
        )

        # Restore original board
        player.board = original_board
        self._current_ghost_combat_boards = previous_ghost_combat_boards

        self.in_combat = False

    def _snapshot_minion_for_combat(self, minion: Minion) -> Minion:
        """Create a combat clone of a minion with deep-copied mutable state.

        Combat operates on clones so that original boards are not affected
        by combat-only buffs, damage, or deaths.
        """
        clone = copy.copy(minion)
        clone.tags = minion.tags.copy()
        clone._buffs = [copy.copy(buff) for buff in minion._buffs]
        clone._script_overrides = dict(minion._script_overrides)
        # Clear event listeners — they reference the original entity and must
        # not fire during combat on the clone. Combat mechanics (deathrattle,
        # reborn, avenge) are dispatched directly through _check_deaths(), not
        # the event listener system.
        clone._events = []
        return clone

    def _run_combat(self, player_a: Player, player_b: Player) -> None:
        """Run a single combat between two players."""
        self.in_combat = True
        previous_combat_opponents = self._current_combat_opponents
        self._current_combat_opponents = {
            player_a: player_b,
            player_b: player_a,
        }

        # Reset anomaly SoC guard so effects fire once per combat
        if self.active_anomaly is not None and not isinstance(self.active_anomaly, bool):
            self.active_anomaly._soc_triggered = False

        # Save original boards and graveyards — combat runs on snapshots
        original_board_a = list(player_a.board)
        original_board_b = list(player_b.board)
        original_graveyard_a = list(player_a.graveyard)
        original_graveyard_b = list(player_b.graveyard)

        # Replace boards with combat clones
        player_a.board = [self._snapshot_minion_for_combat(m) for m in original_board_a]
        player_b.board = [self._snapshot_minion_for_combat(m) for m in original_board_b]
        # Clear graveyards — combat deaths are tracked in _combat_death_log
        player_a.graveyard = []
        player_b.graveyard = []

        board_a = player_a.get_board_minions()
        board_b = player_b.get_board_minions()

        for m in board_a + board_b:
            m.reset_combat_state()

        # Reset combat death log + summon log
        self._combat_death_log = []
        self._combat_summon_log = []

        # Start of Combat effects
        self._trigger_start_of_combat(board_a, player_a)
        self._trigger_start_of_combat(board_b, player_b)
        self.resolve_queue()

        # Determine first attacker
        if len(board_a) > len(board_b):
            attacker_side, defender_side = board_a, board_b
            attacker_player, defender_player = player_a, player_b
        elif len(board_b) > len(board_a):
            attacker_side, defender_side = board_b, board_a
            attacker_player, defender_player = player_b, player_a
        else:
            # Random
            if self.rng.choice([True, False]):
                attacker_side, defender_side = board_a, board_b
                attacker_player, defender_player = player_a, player_b
            else:
                attacker_side, defender_side = board_b, board_a
                attacker_player, defender_player = player_b, player_a

        # Log combat start
        self._combat_event_log.append({
            'event': 'combat_start',
            'turn': self.turn,
            'p1': player_a.get_tag(GameTag.NAME) or str(player_a.entity_id), 'p2': player_b.get_tag(GameTag.NAME) or str(player_b.entity_id),
            'p1_board': [f"{m.atk}/{m.health}" for m in board_a if not m.dead],
            'p2_board': [f"{m.atk}/{m.health}" for m in board_b if not m.dead],
            'first_attacker': attacker_player.get_tag(GameTag.NAME) or str(attacker_player.entity_id),
        })

        # Combat loop
        round_limit = 1000  # Prevent infinite loops
        for _ in range(round_limit):
            # Get next attacker from attacker_side
            attacker = self._get_next_attacker(attacker_side)
            if attacker is None:
                break

            # Choose target from defender_side
            target = self._choose_attack_target(defender_side)
            if target is None:
                break

            from hsrl.core.actions import Attack
            att_atk, att_hp = attacker.atk, attacker.health
            def_atk, def_hp = target.atk, target.health
            self.queue_action(Attack(attacker, target))
            self.resolve_queue()
            # Log attack outcome
            atk_alive = not attacker.dead
            def_alive = not target.dead
            self._combat_event_log.append({
                'event': 'attack',
                'attacker': attacker.get_tag(GameTag.NAME) or '?',
                'atk_before': f"{att_atk}/{att_hp}",
                'atk_after': f"{attacker.atk}/{attacker.health}",
                'atk_dead': not atk_alive,
                'defender': target.get_tag(GameTag.NAME) or '?',
                'def_before': f"{def_atk}/{def_hp}",
                'def_after': f"{target.atk}/{target.health}",
                'def_dead': not def_alive,
            })

            # Swap sides
            self._last_defender = defender_player
            attacker_side, defender_side = defender_side, attacker_side
            attacker_player, defender_player = defender_player, attacker_player

            # Check if combat should end
            living_a = [m for m in board_a if not m.dead]
            living_b = [m for m in board_b if not m.dead]
            if not living_a or not living_b:
                break

        # Calculate damage
        self._resolve_combat_damage(player_a, player_b, board_a, board_b)

        # Log combat end
        living_a = [m for m in board_a if not m.dead]
        living_b = [m for m in board_b if not m.dead]
        winner = player_a if living_a else (player_b if living_b else None)
        self._combat_event_log.append({
            'event': 'combat_end',
            'survivors_p1': len(living_a), 'survivors_p2': len(living_b),
            'p1_alive': player_a.is_alive, 'p2_alive': player_b.is_alive,
            'winner': winner.get_tag(GameTag.NAME) or str(winner.entity_id) if winner else 'draw',
        })

        # Tarecgosa Sticker: persist combat-gained stats for left/right dragons
        self._persist_combat_stats(player_a, board_a, original_board_a)
        self._persist_combat_stats(player_b, board_b, original_board_b)

        self._discard_state_for_entities(
            (
                board_a
                + board_b
                + player_a.graveyard
                + player_b.graveyard
                + self._combat_death_log
                + self._combat_summon_log
            ),
        )

        # Restore original boards and graveyards
        player_a.board = original_board_a
        player_b.board = original_board_b
        player_a.graveyard = original_graveyard_a
        player_b.graveyard = original_graveyard_b

        # Track opponent's last combat board (for discover-from-opponent effects)
        player_a.last_opponent_board = [m for m in board_b if not m.dead]
        player_b.last_opponent_board = [m for m in board_a if not m.dead]

        # ── Save combat memory for POMDP value network ──
        self._save_combat_record(player_a, player_b, board_a, board_b)

        self._current_combat_opponents = previous_combat_opponents
        self.in_combat = False

    def _persist_combat_stats(self, player, combat_board, original_board):
        """Tarecgosa Sticker: persist combat-gained stats for left/right dragons."""
        if not player.get_tag(GameTag.COMBAT_PERSIST_DRAGONS):
            return
        living_combat = [m for m in combat_board if not m.dead]
        if not living_combat:
            return
        leftmost = living_combat[0]
        rightmost = living_combat[-1]

        for clone in (leftmost, rightmost):
            if clone.race != Race.DRAGON:
                continue
            # Find the original by matching position in the combat board to original
            try:
                idx = combat_board.index(clone)
                if idx < len(original_board):
                    original = original_board[idx]
                    # Copy combat-gained buffs (ATK/HEALTH gained during combat)
                    combat_atk = clone.atk
                    combat_hp = clone.max_health
                    orig_atk = original.atk
                    orig_hp = original.max_health
                    atk_gain = combat_atk - orig_atk
                    hp_gain = combat_hp - orig_hp
                    if atk_gain > 0 or hp_gain > 0:
                        from hsrl.core.actions import BuffEnchantment
                        original.add_buff(BuffEnchantment(atk=max(0, atk_gain), health=max(0, hp_gain)))
                        original.set_tag(GameTag.HEALTH, original.max_health)
                    # Copy keywords gained during combat
                    for kw in [GameTag.DIVINE_SHIELD, GameTag.TAUNT, GameTag.WINDFURY,
                               GameTag.REBORN, GameTag.POISONOUS, GameTag.VENOMOUS]:
                        if clone.has_tag(kw) and not original.has_tag(kw):
                            original.set_tag(kw, True)
            except (ValueError, IndexError):
                continue

    # ── Combat Memory Tracking ──────────────────────────────────────────

    def _save_combat_record(self, player_a: Player, player_b: Player,
                            board_a: List[Minion], board_b: List[Minion]) -> None:
        """Record per-player per-opponent combat outcome for POMDP features."""
        living_a = [m for m in board_a if not m.dead]
        living_b = [m for m in board_b if not m.dead]

        stats_a = sum(m.atk + m.health for m in living_a)
        stats_b = sum(m.atk + m.health for m in living_b)

        if not living_a and not living_b:
            result_a = result_b = 0.5
        elif living_a and not living_b:
            result_a, result_b = 1.0, 0.0
        elif living_b and not living_a:
            result_a, result_b = 0.0, 1.0
        elif stats_a > stats_b:
            result_a, result_b = 1.0, 0.0
        elif stats_b > stats_a:
            result_a, result_b = 0.0, 1.0
        else:
            result_a = result_b = 0.5

        # Damage formula (matches _resolve_combat_damage):
        # winner.tavern_tier + sum(survivor tiers), capped
        def _combat_damage(winner, survivors):
            if not survivors:
                return 0
            dmg = winner.tavern_tier
            for m in survivors:
                dmg += m.tech_level
            cap = self._get_damage_cap()
            if cap is not None:
                dmg = min(dmg, cap)
            return dmg

        dmg_a = _combat_damage(player_a, living_a) if living_a and not living_b else (
            _combat_damage(player_a, living_a) if (living_a and living_b and stats_a > stats_b) else 0)
        dmg_b = _combat_damage(player_b, living_b) if living_b and not living_a else (
            _combat_damage(player_b, living_b) if (living_b and living_a and stats_b > stats_a) else 0)

        # Player A's record against B
        if player_a.entity_id not in self.combat_memory:
            self.combat_memory[player_a.entity_id] = {}
        self.combat_memory[player_a.entity_id][player_b.entity_id] = CombatRecord(
            board=[m for m in living_b],
            turn=self.turn,
            damage_dealt=dmg_a,
            damage_taken=dmg_b,
            result=result_a,
        )

        # Player B's record against A
        if player_b.entity_id not in self.combat_memory:
            self.combat_memory[player_b.entity_id] = {}
        self.combat_memory[player_b.entity_id][player_a.entity_id] = CombatRecord(
            board=[m for m in living_a],
            turn=self.turn,
            damage_dealt=dmg_b,
            damage_taken=dmg_a,
            result=result_b,
        )

    def track_triple(self, player: Player, tier: int) -> None:
        """Record a triple discovery at the given tavern tier."""
        pid = player.entity_id
        if pid not in self._triples_by_tier:
            self._triples_by_tier[pid] = {}
        self._triples_by_tier[pid][tier] = self._triples_by_tier[pid].get(tier, 0) + 1

    def get_triples_by_tier(self, player: Player) -> Dict[int, int]:
        """Get triples discovered per tier for a player."""
        return self._triples_by_tier.get(player.entity_id, {})

    def track_tavern_upgrade(self, player: Player, new_tier: int) -> None:
        """Record when a player upgrades to each tavern tier."""
        pid = player.entity_id
        if pid not in self._tavern_upgrade_turns:
            self._tavern_upgrade_turns[pid] = {}
        if new_tier not in self._tavern_upgrade_turns[pid]:
            self._tavern_upgrade_turns[pid][new_tier] = self.turn

    def get_tavern_upgrade_turns(self, player: Player) -> Dict[int, int]:
        """Get {tier: turn} for a player's tavern upgrades."""
        return self._tavern_upgrade_turns.get(player.entity_id, {})

    def _get_next_attacker(self, board: List[Minion]) -> Optional[Minion]:
        """Get the leftmost living minion that can attack."""
        for m in board:
            if not m.dead and m.can_attack:
                return m
        return None

    def _choose_attack_target(self, board: List[Minion]) -> Optional[Minion]:
        """Choose a random target, respecting Taunt."""
        living = [
            m for m in board
            if self.is_random_targetable_minion(m)
        ]
        if not living:
            return None
        taunts = [m for m in living if m.taunt]
        if taunts:
            return self.rng.choice(taunts)
        return self.rng.choice(living)

    def _collect_trinket_event_actions(
        self,
        player: Player,
        method_name: str,
        **kwargs,
    ) -> list:
        """Return actions generated by method_name on all matching trinkets."""
        queued_actions = []
        for trinket in player.trinkets:
            if not trinket.data.scripts:
                continue
            fn = getattr(trinket.data.scripts, method_name, None)
            if fn and callable(fn):
                if kwargs:
                    result = fn(trinket, self, **kwargs)
                else:
                    result = fn(trinket, self)
                if result is not None:
                    if isinstance(result, (list, tuple)):
                        for action in result:
                            if action is not None:
                                queued_actions.append((action, trinket))
                    elif isinstance(result, Action):
                        queued_actions.append((result, trinket))
        return queued_actions

    def _dispatch_trinket_event(
        self,
        player: Player,
        method_name: str,
        immediate: bool = False,
        **kwargs,
    ) -> None:
        """Call method_name on all player trinkets that have it.
        Extra kwargs are passed to the method (e.g. played_card=...)."""
        queued_actions = self._collect_trinket_event_actions(
            player,
            method_name,
            **kwargs,
        )
        if immediate:
            for action, source in reversed(queued_actions):
                self.queue_action_front(action, source=source)
        else:
            for action, source in queued_actions:
                self.queue_action(action, source=source)

    def _trigger_start_of_turn(self) -> None:
        """Trigger all Start of Turn effects for each alive player's board."""
        # Priority 0: Anomaly Start of Turn effects (global)
        if (self.active_anomaly is not None
                and not isinstance(self.active_anomaly, bool)
                and self.active_anomaly.data
                and self.active_anomaly.data.scripts):
            sot = getattr(self.active_anomaly.data.scripts, 'start_of_turn', None)
            if sot and callable(sot):
                result = sot(self.active_anomaly, self)
                if result:
                    if isinstance(result, (list, tuple)):
                        for action in result:
                            self.queue_action(action, source=self.active_anomaly)
                    else:
                        self.queue_action(result, source=self.active_anomaly)
        for p in self.players:
            if not p.is_alive:
                continue
            # Priority 1: Trinket Start of Turn effects
            for trinket in p.trinkets:
                sot = trinket.start_of_turn
                if sot:
                    if isinstance(sot, (list, tuple)):
                        for action in sot:
                            self.queue_action(action, source=trinket)
                    else:
                        self.queue_action(sot, source=trinket)
            # Priority 2: Hand-card Start of Turn effects
            for card in list(p.hand):
                sot = card.start_of_turn
                if sot:
                    if isinstance(sot, (list, tuple)):
                        for action in sot:
                            self.queue_action(action, source=card)
                    else:
                        self.queue_action(sot, source=card)
            # Priority 3: Minion Start of Turn effects
            for m in p.board:
                if m.dead:
                    continue
                sot = m.start_of_turn
                if sot:
                    if isinstance(sot, (list, tuple)):
                        for action in sot:
                            self.queue_action(action, source=m)
                    else:
                        self.queue_action(sot, source=m)

    def _trigger_end_of_turn(self) -> None:
        """Trigger all End of Turn effects for each alive player's board."""
        for p in self.players:
            if not p.is_alive:
                continue
            # Priority 1: Trinket End of Turn effects
            for trinket in p.trinkets:
                eot = trinket.end_of_turn
                if eot:
                    if isinstance(eot, (list, tuple)):
                        for action in eot:
                            self.queue_action(action, source=trinket)
                    else:
                        self.queue_action(eot, source=trinket)
            # Priority 2: Minion End of Turn effects
            for m in p.board:
                if m.dead:
                    continue
                eot = m.end_of_turn
                if eot:
                    times = 2 if self._end_of_turns_are_doubled(p) else 1
                    for _ in range(times):
                        if isinstance(eot, (list, tuple)):
                            for action in eot:
                                self.queue_action(action, source=m)
                        else:
                            self.queue_action(eot, source=m)

    def _generate_spellcraft_spells(self) -> None:
        """Generate a temporary Spellcraft spell for each Spellcraft minion/trinket.

        Each Spellcraft minion/trinket produces one spell at the start of each Recruit phase.
        The spell goes to the player's hand and is discarded if not played by end of turn.
        """
        for p in self.players:
            if not p.is_alive:
                continue
            # Minion Spellcraft
            for m in p.board:
                if len(p.hand) >= MAX_HAND_SIZE:
                    break
                if m.dead:
                    continue
                if not m.has_tag(GameTag.SPELLCRAFT):
                    continue
                # Get the spell card_id from the minion's script
                if not m.data.scripts:
                    continue
                spellcraft_fn = getattr(m.data.scripts, "spellcraft", None)
                if spellcraft_fn is None or not callable(spellcraft_fn):
                    continue
                spell_id = spellcraft_fn(m, self)
                if spell_id is None:
                    continue
                # If golden, get the golden variant. Battlegrounds data uses
                # both legacy "_GOLDEN" and current "_G" token suffixes.
                if m.is_golden:
                    for golden_id in (spell_id + "_GOLDEN", spell_id + "_G"):
                        if golden_id in self.card_db:
                            spell_id = golden_id
                            break
                # Create spell card and add to hand
                spell = self.create_spell(spell_id)
                if spell is None:
                    continue
                spell.set_tag(GameTag.SPELLCRAFT_SPELL, True)
                self.add_to_hand(p, spell, check_triple=False)
            # Trinket Spellcraft
            for trinket in p.trinkets:
                if len(p.hand) >= MAX_HAND_SIZE:
                    break
                if not trinket.data.scripts:
                    continue
                spellcraft_fn = getattr(trinket.data.scripts, "spellcraft", None)
                if spellcraft_fn is None or not callable(spellcraft_fn):
                    continue
                spell_id = spellcraft_fn(trinket, self)
                if spell_id is None:
                    continue
                spell = self.create_spell(spell_id)
                if spell is None:
                    continue
                spell.set_tag(GameTag.SPELLCRAFT_SPELL, True)
                self.add_to_hand(p, spell, check_triple=False)

    def _cleanup_spellcraft_spells(self) -> None:
        """Remove unplayed Spellcraft spells from all players' hands."""
        for p in self.players:
            to_remove = [m for m in p.hand if m.has_tag(GameTag.SPELLCRAFT_SPELL)]
            for m in to_remove:
                p.hand.remove(m)
                m.zone = Zone.REMOVED

    def _trigger_start_of_combat(self, board: List[Minion], player: Player) -> None:
        # Broadcast to global listeners (hero powers, etc.)
        self.broadcast(START_OF_COMBAT, player)

        # Priority 0: Anomaly Start of Combat effects (global, once per combat)
        if (self.active_anomaly is not None
                and not isinstance(self.active_anomaly, bool)
                and self.active_anomaly.data
                and self.active_anomaly.data.scripts
                and not getattr(self.active_anomaly, '_soc_triggered', False)):
            soc = getattr(self.active_anomaly.data.scripts, 'start_of_combat', None)
            if soc and callable(soc):
                self.active_anomaly._soc_triggered = True
                result = soc(self.active_anomaly, self)
                if result:
                    if isinstance(result, (list, tuple)):
                        for action in result:
                            self.queue_action(action, source=self.active_anomaly)
                    else:
                        self.queue_action(result, source=self.active_anomaly)

        # Priority 1: Trinket Start of Combat effects
        for trinket in player.trinkets:
            soc = trinket.start_of_combat
            if soc:
                if isinstance(soc, (list, tuple)):
                    for action in soc:
                        self.queue_action(action, source=trinket)
                else:
                    self.queue_action(soc, source=trinket)

        # Priority 2: Minion Start of Combat effects
        for m in board:
            soc = m.start_of_combat
            if soc:
                if isinstance(soc, (list, tuple)):
                    for action in soc:
                        self.queue_action(action, source=m)
                else:
                    self.queue_action(soc, source=m)

        # Priority 3: Repeat if SoC doubled (Valdrakken Wind Chimes)
        if player.get_tag(GameTag.START_OF_COMBAT_DOUBLED):
            for trinket in player.trinkets:
                soc = trinket.start_of_combat
                if soc:
                    if isinstance(soc, (list, tuple)):
                        for action in soc:
                            self.queue_action(action, source=trinket)
                    else:
                        self.queue_action(soc, source=trinket)
            for m in board:
                soc = m.start_of_combat
                if soc:
                    if isinstance(soc, (list, tuple)):
                        for action in soc:
                            self.queue_action(action, source=m)
                    else:
                        self.queue_action(soc, source=m)

    def _resolve_combat_damage(self, p1: Player, p2: Player, board1: List[Minion], board2: List[Minion]) -> None:
        """Deal damage to the losing player based on surviving minions.
        If both boards are empty (draw), the defender takes 1 damage (tiebreaker).
        """
        living1 = [m for m in board1 if not m.dead]
        living2 = [m for m in board2 if not m.dead]

        if living1 and not living2:
            winner, loser = p1, p2
            survivors = living1
        elif living2 and not living1:
            winner, loser = p2, p1
            survivors = living2
        else:
            # Draw — both boards empty (simultaneous wipe)
            # Neither hero takes damage
            return

        if loser is None:
            return

        # Damage = winner's tavern tier + sum of survivors' tavern tiers
        # Tokens count as tier 1
        damage = winner.tavern_tier
        for m in survivors:
            tier = m.tech_level
            damage += tier

        # Apply damage cap
        cap = self._get_damage_cap()
        if cap is not None:
            damage = min(damage, cap)

        # Deal damage to loser
        self._deal_player_damage(loser, damage)
        self.broadcast(PLAYER_DAMAGE_TAKEN, loser, damage, winner)

    def _get_damage_cap(self) -> Optional[int]:
        """Return the current damage cap, or None if removed."""
        # Anomaly override: Curse of Aggramar
        if (self.active_anomaly is not None
                and not isinstance(self.active_anomaly, bool)):
            override = getattr(self.active_anomaly, '_damage_cap_override', None)
            if override is not None:
                return override
        alive_count = sum(1 for p in self.players if p.is_alive)
        if alive_count <= 4:
            return None
        if self.turn <= 3:
            return 5
        elif self.turn <= 7:
            return 10
        else:
            return 15

    def _deal_player_damage(self, player: Player, damage: int) -> None:
        """Apply damage to a player's health, considering armor."""
        armor = player.armor
        if armor > 0:
            remaining = max(0, damage - armor)
            player.armor = armor - (damage - remaining)
            damage = remaining
        if damage > 0:
            # Eleventh Hour: prevent fatal combat damage, gain 11 gold next turn
            if (self.active_anomaly is not None
                    and hasattr(self.active_anomaly, '_eleventh_hour')
                    and not getattr(player, '_eleventh_hour_used', False)
                    and damage >= player.health):
                player._eleventh_hour_used = True
                player.health = 1  # survive at 1 HP
                next_turn = self.turn + 1
                p_ref = player
                self.schedule_turn_action(next_turn,
                    lambda g, t: g.queue_action(GainGold(p_ref, 11)))
                return
            player.health -= damage
        if player.health <= 0 and not hasattr(player, '_death_order'):
            player.set_tag(GameTag.PLAYSTATE, PlayState.LOST)
            player._death_turn = self.turn
            self._death_counter += 1
            player._death_order = self._death_counter
            self.broadcast(PLAYER_DEFEATED, player)

    def _end_combat_phase(self) -> None:
        self.broadcast("END_OF_COMBAT", self.turn)
        self.broadcast(COMBAT_END, self.turn)
        # Fill buddy meters after combat
        self._fill_buddy_meters()
        # Let Tarecgosa/Persistent Poet snapshot combat-gained stats
        self.broadcast(PRE_COMBAT_CLEANUP, self.turn)
        # Return combat-summoned minions to hand before cleanup
        from hsrl.core.actions import ReturnCombatSummons
        ReturnCombatSummons().do(None, self)
        # Remove temporary buffs from surviving minions
        self._clear_temporary_buffs()
        # Clean up boards (remove dead, return living to recruit board)
        for p in self.players:
            p.board = [m for m in p.board if not m.dead]
            p.graveyard.clear()
        self._check_game_over()
        if self.state == State.RUNNING:
            self.turn += 1
            self._start_recruit_phase()

    # ── Buddy System ─────────────────────────────────────────────────────────

    def _assign_buddies(self) -> None:
        """Assign a random buddy card to each player from the registered pool."""
        buddy_pool = [
            cid for cid, data in self.card_db._cards.items()
            if '_Buddy' in cid and data.cardtype == CardType.MINION
            and '_Buddy_G' not in cid and not cid.endswith('Buddy_e')
        ]
        if not buddy_pool:
            return
        import random
        for p in self.players:
            if p._buddy_card_id is None:
                p._buddy_card_id = self.rng.choice(buddy_pool)

    def _fill_buddy_meters(self) -> None:
        """Fill buddy meters after combat. Each player's surviving minions
        and killed enemy minions contribute to the meter."""
        for p in self.players:
            if not p.is_alive or p._buddy_obtained:
                continue
            if p._buddy_card_id is None:
                continue

            # Count surviving friendly minions
            survivors = len([m for m in p.board if not m.dead])
            # Count enemies this player killed (from combat death log)
            killed = len([m for m in self._combat_death_log
                         if m.controller is not None and m.controller != p])

            # Anomaly: quest-for-buddy — gain from quests not combat meter
            anomaly = self.active_anomaly
            if anomaly is not None and not isinstance(anomaly, bool):
                if getattr(anomaly, '_quest_for_buddy', False):
                    p._buddy_meter = min(p._buddy_meter + 25, p._buddy_meter_max)
                    continue

            # Standard meter fill: 1 point per surviving minion + enemy killed
            fill_amount = survivors + killed
            p._buddy_meter = min(p._buddy_meter + fill_amount, p._buddy_meter_max)

    def get_buddy(self, player: "Player") -> Optional["Minion"]:
        """Player purchases their buddy. Returns the buddy minion or None."""
        anomaly = self.active_anomaly
        if anomaly is not None and isinstance(anomaly, bool):
            anomaly = None

        if player._buddy_card_id is None:
            return None

        # Third button: golden buddy upgrade after normal buddy obtained
        if player._buddy_obtained:
            if (anomaly is None
                    or not getattr(anomaly, '_buddy_third_button', False)
                    or player._buddy_golden_available):
                return None
            # Allow golden buddy purchase
            if len(player.hand) >= MAX_HAND_SIZE:
                return None
            cost = max(1, player._buddy_cost // 2)
            if player.gold < cost:
                return None
            from hsrl.core.actions import SpendGold
            self.queue_action(SpendGold(player, cost))
            golden_id = player._buddy_card_id.replace('_Buddy', '_Buddy_G')
            if golden_id == player._buddy_card_id:
                golden_id = player._buddy_card_id + '_G'
            buddy = self.create_minion(golden_id)
            if buddy is None:
                return None
            buddy.set_tag(GameTag.GOLDEN, True)
            buddy.atk = buddy.atk * 2
            buddy.health = buddy.health * 2
            if not self.add_to_hand(player, buddy, check_triple=False):
                return None
            player._buddy_golden_available = True
            self.resolve_queue()
            return buddy

        if player._buddy_meter < player._buddy_meter_max:
            return None
        if len(player.hand) >= MAX_HAND_SIZE:
            return None

        # Check gold
        cost = player._buddy_cost
        # Anomaly: cost per buy reduction
        if anomaly is not None:
            if getattr(anomaly, '_buddy_cost_per_buy', False):
                cost = max(1, cost - 1)

        if player.gold < cost:
            return None

        from hsrl.core.actions import SpendGold
        self.queue_action(SpendGold(player, cost))

        buddy = self.create_minion(player._buddy_card_id)
        if buddy is None:
            return None

        # Anomaly: buddies have all types
        if anomaly is not None:
            if getattr(anomaly, '_buddies_all_types', False):
                buddy.set_tag(GameTag.RACE, Race.ALL)

        if not self.add_to_hand(player, buddy):
            return None
        player._buddy_obtained = True

        # Anomaly: discover on buddy buy
        if anomaly is not None:
            if getattr(anomaly, '_buddy_discover_on_buy', False):
                from hsrl.core.actions import DiscoverMinion
                self.queue_action(DiscoverMinion(player))

        self.resolve_queue()
        return buddy

    def _not_eliminated_players(self) -> List[Player]:
        return [
            p for p in self.players
            if p.health > 0 and not hasattr(p, "_death_order")
        ]

    def _check_game_over(self) -> None:
        alive = self._not_eliminated_players()
        if len(alive) <= 1:
            self.state = State.COMPLETE
            for p in alive:
                p.set_tag(GameTag.PLAYSTATE, PlayState.WON)

    # ── Representation ──

    def __repr__(self) -> str:
        return f"<Game turn={self.turn} step={self.step.name} players={len(self.players)}>"

    # ── Game Runner ──

    def run_turn(self) -> None:
        """Execute one complete game turn: recruit → combat → check deaths."""
        if self.state != State.RUNNING:
            return
        # _start_recruit_phase is called by _end_combat_phase or start_game
        if self.turn == 0:
            self._start_recruit_phase()
        self._auto_recruit_actions()
        self.end_recruit_phase()
        # _end_combat_phase → _check_game_over → _start_recruit_phase (next turn)

    def _auto_recruit_actions(self) -> None:
        """Auto-play recruit phase actions for all alive players.

        For each alive player, attempts to:
        1. Spend gold on the best available minion in tavern
        2. Use hero power if affordable
        3. Upgrade tavern if affordable and beneficial

        Auto-resolves any pending TargetedAction with random selection,
        since heuristic players don't have target preferences.
        """
        import random

        for p in self.players:
            if not p.is_alive:
                continue
            self.active_player = p
            timer = self._start_auto_recruit_turn_timer(p)
            try:
                self._auto_player_turn(p)
                self.resolve_queue()
                # Auto-resolve any pending targeted actions randomly
                while self._pending_targeted_queue:
                    self.auto_resolve_pending_target()
                # Auto-resolve pending discover/choice randomly for heuristic players
                while self._pending_choice is not None:
                    self.resolve_pending_choice(self.rng.randrange(len(self._pending_choice.options)))
            finally:
                self._finish_auto_recruit_turn_timer(p, timer)

    def resolve_pending_choice(self, index: int) -> None:
        """Resolve the current PendingChoice with the given option index.
        Called by the RL agent (or heuristic bot) to make a discover selection.
        """
        if self._pending_choice is None:
            return
        self._pending_choice.resolve(index, self)
        self._pending_choice = None
        self.resolve_queue()

    @staticmethod
    def _board_score(board: list, player: Optional[Player] = None) -> int:
        """Total stats score: sum of (atk + health), plus trinket/aura bonuses."""
        base = sum(m.atk + m.health for m in board)
        if player is None:
            return base
        # Add aura bonuses from hero powers and trinkets
        bonus = 0
        for m in board:
            a, h = player.get_global_aura_bonus(m)
            bonus += a + h
        return base + bonus

    def _auto_player_turn(self, player: Player) -> None:
        """Greedy Q-score heuristic: for every affordable minion, evaluate the
        board after buying + playing it. Pick the action that gives the highest
        total board stats. When board is full, consider selling the weakest
        minion to make room if it yields a net stat gain and gold >= 3."""
        player_policy = getattr(player, "recruit_policy", None)
        if player_policy is not None:
            player_policy.play_turn(self, player)
            return

        policy_name = getattr(self, "recruit_policy_name", "strategic")
        if policy_name in ("strategic", "smart", "undead-focus"):
            if self._strategic_recruit_policy is None:
                if policy_name == "smart":
                    from hsrl.agents.smart_strategic_policy import SmartStrategicPolicy

                    self._strategic_recruit_policy = SmartStrategicPolicy()
                elif policy_name == "undead-focus":
                    from hsrl.agents.undead_focus_policy import UndeadFocusPolicy

                    self._strategic_recruit_policy = UndeadFocusPolicy()
                else:
                    from hsrl.agents.strategic_policy import StrategicRecruitPolicy

                    self._strategic_recruit_policy = StrategicRecruitPolicy()
            self._strategic_recruit_policy.play_turn(self, player)
            return

        from hsrl.core.actions import SpendGold, UpgradeTavern

        # ── Trinket selection: score and buy best affordable trinket ──
        if player._pending_trinket_offers:
            offers = player._pending_trinket_offers
            best_idx = max(
                range(len(offers)),
                key=lambda i: self._score_trinket_for_player(offers[i], player)
            )
            self.buy_trinket(player, best_idx)

        max_attempts = 30
        attempts = 0

        def _minion_score(m):
            a, h = player.get_global_aura_bonus(m)
            return m.atk + m.health + a + h

        # Target tier by turn: standard Battlegrounds leveling curve.
        # Reach tier 2 by turn 3, tier 3 by turn 5, tier 4 by turn 7, etc.
        # Small random offset per player for diversity (some greed, some aggro).
        _BASE_TARGET = {1:1, 2:1, 3:2, 4:2, 5:3, 6:3, 7:4, 8:4, 9:5, 10:5, 11:6}
        target_tier = _BASE_TARGET.get(self.turn, 6)

        while player.gold > 0 and attempts < max_attempts:
            attempts += 1

            board = player.get_board_minions()
            current_score = self._board_score(board, player)
            upgrade_cost = player.get_tag(GameTag.TAVERN_UPGRADE_COST, 5)

            # ── Upgrade priority: if behind curve and can afford it ──
            if (player.gold >= upgrade_cost and player.tavern_tier < 6
                    and player.tavern_tier < target_tier):
                self.queue_action(UpgradeTavern(player))
                self.resolve_queue()
                continue

            # ── If board full, sell weakest if it frees gold for a buy ──
            if len(board) >= 7 and player.gold >= 1:
                weakest = min(board, key=_minion_score)
                projected_gold = player.gold + 1
                if projected_gold >= 3:
                    self.sell_minion(player, weakest)
                    board = player.get_board_minions()
                    current_score = self._board_score(board, player)
                    if player.gold <= 0:
                        break
                    continue  # Re-evaluate after selling

            # ── Evaluate every affordable tavern minion ──
            affordable = [m for m in player.tavern
                          if not m.dead and m.get_tag(GameTag.CARDTYPE, CardType.INVALID) == CardType.MINION
                          and m.get_tag(GameTag.COST, 3) <= player.gold
                          and len(player.hand) < MAX_HAND_SIZE]

            best_score = current_score
            best_action = None  # (action_type, buy_target, replace_target)

            if affordable:
                for candidate in affordable:
                    ca, ch = player.get_global_aura_bonus(candidate)
                    cand_score = candidate.atk + candidate.health + ca + ch

                    if len(board) < 7:
                        score = current_score + cand_score
                        if score > best_score:
                            best_score = score
                            best_action = ("buy_play", candidate, None)
                    else:
                        weakest = min(board, key=_minion_score)
                        wa, wh = player.get_global_aura_bonus(weakest)
                        weakest_score = weakest.atk + weakest.health + wa + wh
                        net_change = cand_score - weakest_score
                        if net_change > 0:
                            score = current_score + net_change
                            if score > best_score:
                                best_score = score
                                best_action = ("sell_buy_play", candidate, weakest)

            # ── Evaluate affordable tavern spells ──
            affordable_spells = [m for m in player.tavern
                                 if not m.dead and m.get_tag(GameTag.CARDTYPE, CardType.INVALID) == CardType.SPELL
                                 and m.get_tag(GameTag.COST, 0) <= player.gold
                                 and len(player.hand) < MAX_HAND_SIZE]

            for spell in affordable_spells:
                spell_cost = spell.get_tag(GameTag.COST, 0)
                spell_score = self._estimate_spell_value(spell, player, board, current_score)
                if spell_score > best_score:
                    best_score = spell_score
                    best_action = ("buy_play_spell", spell, None)

            if best_action:
                action_type, buy_target, replace_target = best_action
                if action_type == "sell_buy_play":
                    self.sell_minion(player, replace_target)
                    if player.gold < buy_target.get_tag(GameTag.COST, 3):
                        continue
                if action_type == "buy_play_spell":
                    self.buy_spell(player, buy_target)
                    spell_hand = [m for m in player.hand
                                  if m.get_tag(GameTag.CARDTYPE) == CardType.SPELL]
                    if spell_hand:
                        self.play_spell(player, spell_hand[-1])
                    continue
                self.buy_minion(player, buy_target)
                minion_hand = [m for m in player.hand
                               if m.get_tag(GameTag.CARDTYPE) == CardType.MINION]
                if minion_hand and len(player.get_board_minions()) < 7:
                    self.play_minion(player, minion_hand[-1])
                continue

            # ── Fallback: upgrade tavern (when at or ahead of curve) ──
            if player.gold >= upgrade_cost and player.tavern_tier < 6:
                self.queue_action(UpgradeTavern(player))
                self.resolve_queue()
                continue

            # ── Fallback: refresh ──
            if player.gold >= 1:
                anomaly = self.active_anomaly
                if (anomaly is not None and not isinstance(anomaly, bool)
                        and getattr(anomaly, '_no_manual_refresh', False)):
                    break
                self.refresh_tavern(player)
                self.queue_action(SpendGold(player, 1))
                self.resolve_queue()
                continue

            break

        # ── Play any remaining minions from hand ──
        minion_hand = [m for m in player.hand
                       if m.get_tag(GameTag.CARDTYPE) == CardType.MINION]
        for m in minion_hand:
            if len(player.get_board_minions()) < 7:
                self.play_minion(player, m)

        # ── Play any remaining spells from hand ──
        spell_hand = [m for m in player.hand
                      if m.get_tag(GameTag.CARDTYPE) == CardType.SPELL]
        for m in spell_hand:
            self.play_spell(player, m)

    @staticmethod
    def _estimate_spell_value(spell, player, board, current_score) -> float:
        """Estimate the board score after buying and playing a tavern spell.

        For simple stat buffs, estimates the net board stat increase.
        For utility spells (gold, refresh, discover), returns a small
        positive bonus to encourage purchase.
        """
        from hsrl.core.enums import CardType
        spell_cost = spell.get_tag(GameTag.COST, 0)
        spell_name = spell.get_tag(GameTag.NAME, '')

        # ── Known buff spells: estimate +ATK/+HP to board ──
        buff_spells = {
            'Fortify': (1, 1), 'Fleeting Vigor': (2, 2),
            'Them Apples': (1, 2), 'Azerite Empowerment': (4, 4),
            'Sacred Gift': (5, 5), 'Corrupted Cupcakes': (3, 2),
            "Saloons Finest": (0, 0),  # Tavern buff, skip
        }
        if spell_name in buff_spells:
            atk_bonus, hp_bonus = buff_spells[spell_name]
            board_size = len(board)
            if board_size > 0:
                return current_score + (atk_bonus + hp_bonus) * min(board_size, 4)
            return current_score

        # ── Tavern buff spells (buff minions in tavern) ──
        tavern_buff_spells = {"Shiny Ring", "Might of Stormwind", "Conflagration",
                              "Easterly Winds", "Saloons Finest", "Time Management"}
        if spell_name in tavern_buff_spells:
            return current_score + 2  # Small bonus for future value

        # ── Gold spells: value = gold gained - cost ──
        gold_spells = {'Gain Gold', 'Overconfidence', 'Staff of Enrichment',
                       'Careful Investment', 'Borrowed Rope', 'Brilliant Deal'}
        if spell_name in gold_spells or 'Gold' in spell_name:
            gold_gain = {'Gain Gold': 2, 'Overconfidence': 3,
                         'Staff of Enrichment': 2}.get(spell_name, 2)
            return current_score + (gold_gain - spell_cost) * 2

        # ── Discover/Get spells: modest value from card generation ──
        discover_spells = {'Recruit a Trainee', 'Hasty Excavation', 'A New Sprout',
                           'Portal in a Fountain', 'Portal in a Crystal',
                           'Chefs Choice', 'Leaf Through Pages', 'Planar Telescope',
                           'Cloning Conch', 'Spitescale Special'}
        if spell_name in discover_spells or 'Discover' in spell_name or 'Get' in spell_name:
            return current_score + 3

        # ── Default: modest positive value for unknown spells, encourages trying ──
        return current_score + 1

    def run_full_game(self, max_turns: int = 50) -> Optional[Player]:
        """Run a complete Battlegrounds game simulation.
        Returns the winning player, or None if max_turns exceeded.
        If all players die simultaneously, the one with highest HP wins.
        """
        if self.state != State.RUNNING:
            self.start_game()

        while self.state == State.RUNNING:
            self.run_turn()
            alive = self._not_eliminated_players()
            if len(alive) == 1:
                self.state = State.COMPLETE
                alive[0].set_tag(GameTag.PLAYSTATE, PlayState.WON)
                return alive[0]
            if len(alive) == 0:
                # All died simultaneously — highest HP before death wins
                self.state = State.COMPLETE
                return max(self.players, key=lambda p: (
                    p.health, p.tavern_tier, len([m for m in p.board if not m.dead])))
            if self.turn >= max_turns:
                self.state = State.COMPLETE
                return max(alive, key=lambda p: p.health)
        alive = self._not_eliminated_players()
        return alive[0] if len(alive) == 1 else None

    @staticmethod
    def create_game(hero_ids: List[str], card_db=None, apply_anomaly: bool = True,
                    hero_power_overrides: Dict[int, str] = None,
                    seed: int = None) -> "Game":
        """Factory: create a Game with players from hero card IDs.

        Args:
            hero_ids: List of hero card IDs (e.g. ['BG20_HERO_100', ...])
            card_db: CardDB instance (uses global CARDS if None)
            apply_anomaly: Whether to apply a random anomaly
            hero_power_overrides: Optional dict mapping player index to
                hero power card_id override (for start-of-game choice)
            seed: Random seed for deterministic replay

        Returns:
            Initialized Game ready to start.
        """
        from hsrl.core.card_db import CARDS
        db = card_db or CARDS
        game = Game([], seed=seed)
        game.card_db = db
        game.init_pool()

        players = []
        for hid in hero_ids:
            p = game.create_player(hid)
            players.append(p)
        game.players = players
        for p in players:
            p.game = game

        # Apply hero power overrides before start_game (start-of-game choice)
        if hero_power_overrides:
            for idx, power_id in hero_power_overrides.items():
                if 0 <= idx < len(players):
                    players[idx].set_tag(GameTag.HERO_POWER, power_id)

        if not apply_anomaly:
            game.active_anomaly = True  # Block anomaly application

        game.start_game()
        return game

    @staticmethod
    def run_game(
        hero_ids: List[str],
        card_db=None,
        max_turns: int = 50,
        seed: int = None,
        apply_anomaly: bool = True,
        hero_power_overrides: Dict[int, str] = None,
    ) -> "Game":
        """Convenience: create and run a full game. Returns the completed Game object."""
        game = Game.create_game(
            hero_ids,
            card_db=card_db,
            apply_anomaly=apply_anomaly,
            hero_power_overrides=hero_power_overrides,
            seed=seed,
        )
        game.run_full_game(max_turns)
        return game


# ── TYPE_CHECKING helpers ──
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from hsrl.core.entity import BaseEntity
    from hsrl.core.events import EventListener
