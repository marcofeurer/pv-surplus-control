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
    pv_surplus: Target | None = None
    reason: str = ""
    reserve_first: bool = False


def allocate_surplus(
    grid: str,
    grid_watts: float | None,
    grid_error: str,
    requests: list[PowerRequest],
) -> dict[DeviceKey, Target]:
    """Allocate in ascending priority order using each device's power source."""
    # Existing ELWA draw has already reduced the measured surplus.
    recoverable = sum(request.available_again for request in requests)
    grid_budget = -grid_watts + recoverable if grid_watts is not None else None

    allocations = {}
    allocated = 0
    blocking_wp_priority: int | None = None
    for request in sorted(
        requests,
        key=lambda item: (item.rank, item.key[0], item.key[1] == ELWA),
    ):
        if request.pv_surplus is None:
            budget = grid_budget
            sources = (grid,)
            reason = request.reason or grid_error
        else:
            raw = request.pv_surplus.raw_watts
            budget = raw + recoverable if raw is not None else None
            sources = request.pv_surplus.sources
            reason = request.reason

        if (
            not reason
            and blocking_wp_priority is not None
            and request.rank > blocking_wp_priority
        ):
            reason = f"Warte auf Wärmepumpe mit Priorität {blocking_wp_priority} → 0 W"

        watts = 0
        if not reason and budget is not None and isfinite(budget):
            # Deduct all higher-priority allocations from the current budget.
            remaining = floor(max(0, budget - allocated))
            watts = min(remaining, request.limit)
            allocated += watts

        if request.reserve_first and blocking_wp_priority is None and (
            reason or watts < request.limit
        ):
            blocking_wp_priority = request.rank

        status = reason if reason else f"Priorität {request.rank} → {watts} W"
        allocations[request.key] = Target(watts, status, sources, budget)
    return allocations
