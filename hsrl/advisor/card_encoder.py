"""Deterministic card id feature encoding.

The adviser state mapper needs compact numeric card-id features in the flat
observation vector. Python's built-in hash is intentionally randomized between
processes, so use a stable digest instead.
"""

from __future__ import annotations

from hashlib import blake2s


def encode_card_id(card_id: str | None) -> float:
    """Encode a card id as a stable float in the range [0.0, 1.0].

    This is not reversible and is not intended to preserve semantic similarity.
    It is a deterministic scalar feature for legacy flat observations.
    """
    if not card_id:
        return 0.0

    digest = blake2s(str(card_id).encode("utf-8"), digest_size=4).digest()
    value = int.from_bytes(digest, byteorder="big", signed=False)
    return value / 0xFFFFFFFF
