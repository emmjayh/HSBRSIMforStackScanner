"""State integrity checks for simulator reliability gates."""

from __future__ import annotations

from typing import List

from hsrl.core.enums import GameTag, Zone


MAX_BOARD_SIZE = 7
MAX_HAND_SIZE = 10
MAX_SECRETS = 5


def _entity_label(entity) -> str:
    card_id = None
    if hasattr(entity, "get_tag"):
        card_id = entity.get_tag(GameTag.CARD_ID, None)
    name = getattr(getattr(entity, "data", None), "name", None)
    return f"{card_id or name or type(entity).__name__}@{id(entity):x}"


def validate_game_integrity(game) -> List[str]:
    """Return invariant violations for stable post-action game states."""
    errors: List[str] = []
    seen = {}

    for player_index, player in enumerate(getattr(game, "players", []) or []):
        prefix = f"player[{player_index}]"

        if len(player.board) > MAX_BOARD_SIZE:
            errors.append(f"{prefix}.board has {len(player.board)} entities")
        if len(player.hand) > MAX_HAND_SIZE:
            errors.append(f"{prefix}.hand has {len(player.hand)} entities")
        if len(player.secrets) > MAX_SECRETS:
            errors.append(f"{prefix}.secrets has {len(player.secrets)} entities")

        secret_ids = [
            secret.get_tag(GameTag.CARD_ID, "")
            for secret in player.secrets
            if hasattr(secret, "get_tag")
        ]
        if len(secret_ids) != len(set(secret_ids)):
            errors.append(f"{prefix}.secrets contains duplicate card ids: {secret_ids}")

        zone_specs = (
            ("board", player.board, Zone.PLAY),
            ("hand", player.hand, Zone.HAND),
            ("tavern", player.tavern, Zone.TAVERN),
            ("graveyard", player.graveyard, Zone.GRAVEYARD),
            ("secrets", player.secrets, Zone.SECRET),
        )

        for zone_name, entities, expected_zone in zone_specs:
            local_seen = set()
            for index, entity in enumerate(entities):
                label = _entity_label(entity)
                marker = id(entity)
                if marker in local_seen:
                    errors.append(f"{prefix}.{zone_name} contains duplicate reference {label}")
                local_seen.add(marker)

                previous = seen.get(marker)
                if previous is not None:
                    errors.append(
                        f"{label} appears in both {previous} and {prefix}.{zone_name}"
                    )
                else:
                    seen[marker] = f"{prefix}.{zone_name}"

                controller = getattr(entity, "controller", None)
                if controller is not player:
                    errors.append(f"{label} in {prefix}.{zone_name} has wrong controller")

                zone = getattr(entity, "zone", None)
                if zone != expected_zone:
                    errors.append(
                        f"{label} in {prefix}.{zone_name} has zone {zone}, "
                        f"expected {expected_zone}"
                    )

                if zone_name == "board":
                    zone_position = getattr(entity, "zone_position", None)
                    if zone_position != index:
                        errors.append(
                            f"{label} has board position {zone_position}, expected {index}"
                        )
                    if getattr(entity, "dead", False):
                        errors.append(f"{label} is dead while still on {prefix}.board")
                elif zone_name != "graveyard":
                    zone_position = getattr(entity, "zone_position", 0)
                    if zone_position not in (0, index):
                        errors.append(
                            f"{label} in {prefix}.{zone_name} has stale position "
                            f"{zone_position}"
                        )

    return errors

