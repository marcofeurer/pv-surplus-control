"""Distribute available PV power among devices sharing a grid meter."""

from collections.abc import Mapping
from dataclasses import dataclass
from math import floor, isfinite
from typing import Any

from .calculation import Target
from .const import DEFAULT_POWER_LIMIT, ELWA


@dataclass(frozen=True, slots=True)
class PrioritySettings:
    """Per-device controls for participation in surplus allocation."""

    rank: int
    power_limit: int
    ready_sensor: str | None = None
    power_sensor: str | None = None

    @classmethod
    def from_options(
        cls, options: Mapping[str, Any], output: str
    ) -> "PrioritySettings":
        """Read settings while keeping previous configurations independent."""
        return cls(
            options.get(f"{output}_priority", 0),
            options.get(f"{output}_power_limit", DEFAULT_POWER_LIMIT),
            options.get(f"{output}_ready_sensor"),
            options.get(f"{output}_power_sensor"),
        )


type DeviceKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class PowerRequest:
    """A device's current claim on the shared surplus budget."""

    key: DeviceKey
    rank: int
    limit: int
    available_again: float = 0
    source_limit: float | None = None
    reason: str = ""


def allocate_surplus(
    grid: str,
    grid_watts: float | None,
    grid_error: str,
    requests: list[PowerRequest],
) -> dict[DeviceKey, Target]:
    """Allocate a single grid budget in ascending priority order."""
    # ELWA draws already present in the grid reading can be redistributed.
    recoverable = sum(request.available_again for request in requests)
    budget = -grid_watts + recoverable if grid_watts is not None else 0
    remaining = floor(max(0, budget)) if isfinite(budget) else 0

    allocations = {}
    for request in sorted(
        requests,
        key=lambda item: (item.rank, item.key[0], item.key[1] == ELWA),
    ):
        reason = request.reason or grid_error
        watts = 0
        if not reason:
            limit = request.limit
            if request.source_limit is not None:
                limit = min(limit, floor(max(0, request.source_limit + recoverable)))
            watts = min(remaining, limit)
            remaining -= watts
        status = reason if reason else f"Priorität {request.rank} → {watts} W"
        allocations[request.key] = Target(
            watts, status, (grid,), budget if grid_watts is not None else None
        )
    return allocations
