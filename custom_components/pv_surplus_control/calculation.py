"""Convert Home Assistant power states into the two output values."""

from dataclasses import dataclass
from datetime import datetime
from math import ceil, floor, isfinite

from homeassistant.core import State, StateMachine

from .const import (
    MODE_EXPORT,
    MODE_OFF,
    MODE_WITHOUT_BATTERY,
    REGISTER_MAX,
    SOURCE_MAX_AGE,
)


@dataclass(frozen=True, slots=True)
class Target:
    """A calculated power target and its source diagnostics."""

    watts: int | None = None
    status: str = ""
    sources: tuple[str, ...] = ()
    raw_watts: float | None = None


def read_watts(
    state: State | None, now: datetime | None = None
) -> tuple[float | None, str]:
    """Read a power sensor, optionally enforcing freshness."""
    if state is None:
        return None, "Entität fehlt"
    if state.attributes.get("restored"):
        return None, "Messwert stammt aus einer Wiederherstellung"
    try:
        watts = float(state.state)
    except ValueError:
        return None, "Messwert ungültig"

    unit = state.attributes.get("unit_of_measurement")
    if unit not in ("W", "kW", "", None):
        return None, "Leistung in W oder kW erforderlich"
    if unit == "kW":
        watts *= 1000
    if not isfinite(watts):
        return None, "Messwert ungültig"
    if now is not None:
        age = (now - state.last_reported).total_seconds()
        if age < 0:
            return None, "Zeitstempel liegt in der Zukunft"
        if age > SOURCE_MAX_AGE:
            return None, (
                f"Quelle seit {ceil(age)} s ohne Meldung (max. {SOURCE_MAX_AGE} s)"
            )
    return watts, ""


def heat_pump_target(
    states: StateMachine,
    *,
    mode: str,
    grid: str,
    pv: tuple[str, ...],
    house: str | None,
    now: datetime,
) -> Target:
    """Calculate a uint16 setpoint with zero fallback for invalid inputs."""
    if mode == MODE_OFF:
        return Target(0, "AUS → 0 W", (grid,))

    if mode == MODE_WITHOUT_BATTERY:
        sources = (*pv, house) if house else pv
        if not pv or not house:
            return Target(0, "PV- oder Hausverbrauchssensor fehlt → 0 W", sources)
    elif mode == MODE_EXPORT:
        sources = (grid,)
    else:
        return Target(0, "WP-Modus ungültig → 0 W")

    values = []
    for entity_id in sources:
        value, error = read_watts(states.get(entity_id), now)
        if error:
            return Target(0, f"{error}: {entity_id} → 0 W", sources)
        assert value is not None
        values.append(value)

    raw = sum(values[:-1]) - values[-1] if mode == MODE_WITHOUT_BATTERY else -values[0]
    if not isfinite(raw) or raw > REGISTER_MAX:
        raw_value = raw if isfinite(raw) else None
        return Target(
            0,
            f"WP-Rohwert ungültig oder über {REGISTER_MAX} W → 0 W",
            sources,
            raw_value,
        )
    watts = floor(max(0, raw) + 0.5)
    return Target(watts, f"{mode} → {watts} W", sources, raw)


def elwa_target(states: StateMachine, grid: str) -> Target:
    """Invert the signed grid power for ELWA independently of the WP mode."""
    watts, error = read_watts(states.get(grid))
    if watts is None:
        return Target(status=f"{error}: {grid}", sources=(grid,))
    raw = -watts
    return Target(floor(raw + 0.5), sources=(grid,), raw_watts=raw)
