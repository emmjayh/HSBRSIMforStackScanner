"""Secret trigger support."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass
class SecretTriggerResult:
    """Outcome returned by a secret script when it reacts to an event."""

    actions: Iterable[Any] = field(default_factory=tuple)
    cancel: bool = False
