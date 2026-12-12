"""Schedule configured outputs and publish their calculated and confirmed states."""

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime
from math import floor

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP, STATE_OFF, STATE_ON
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .calculation import Target, elwa_target, heat_pump_target, read_watts
from .const import (
    CONF_GRID_SENSOR,
    CONF_HOUSE_SENSOR,
    CONF_PV_SENSORS,
    CONF_WP_DEVICE_ID,
    CONF_WP_REGISTER,
    DEFAULT_DEVICE_ID,
    DEFAULT_REGISTER,
    DOMAIN,
    ELWA,
    HEAT_PUMP,
    MODE_EXPORT,
    MODE_OFF,
    MODE_WITHOUT_BATTERY,
    MODES,
    REGISTER_MAX,
)
from .priority import PowerRequest, PrioritySettings
from .transport import ElwaClient, HeatPumpClient, TransportError

_LOGGER = logging.getLogger(__name__)
_DISABLED = "Ausgang deaktiviert"


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Live calculations and most recent transport results."""

    wp: Target = Target(0)
    elwa: Target = Target()
    elwa_priority: Target | None = None
    register: int | None = None
    register_status: str = "Warte auf Registerabruf"
    wp_write_status: str = _DISABLED
    elwa_status: str = _DISABLED
    elwa_http_code: int | None = None
    elwa_last_response: datetime | None = None


class SurplusController(DataUpdateCoordinator[Snapshot]):
    """Keep device requests independent and serialize Modbus operations."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        wp: HeatPumpClient | None,
        elwa: ElwaClient | None,
        release_wp: CALLBACK_TYPE | None,
    ) -> None:
        super().__init__(hass, _LOGGER, config_entry=entry, name=entry.title)
        self._wp = wp
        self._release_wp = release_wp
        self._elwa = elwa
        self.elwa_url = elwa.url if elwa else None
        self.wp_device_id = entry.data.get(CONF_WP_DEVICE_ID, DEFAULT_DEVICE_ID)
        self.wp_register = entry.data.get(CONF_WP_REGISTER, DEFAULT_REGISTER)
        self.grid_sensor = entry.data[CONF_GRID_SENSOR]
        self.entry_id = entry.entry_id
        self._pv = tuple(entry.data.get(CONF_PV_SENSORS, ()))
        self._house = entry.data.get(CONF_HOUSE_SENSOR)
        self._entry = entry
        mode = entry.options.get("mode")
        self.mode = mode if mode in MODES else MODE_EXPORT
        self.enabled = {
            output: entry.options.get(output) is True
            for output, client in ((HEAT_PUMP, wp), (ELWA, elwa))
            if client is not None
        }
        self.data = Snapshot()
        self._tasks: dict[str, asyncio.Task[None]] = {}
        self._next_register_read = 0.0
        self._unregister: CALLBACK_TYPE | None = None
        self._unsub_stop: CALLBACK_TYPE | None = None
        self._elwa_confirmed_watts = 0

        self._publish(**self.calculate_targets(dt_util.utcnow()))

    @callback
    def async_start(self, unregister: CALLBACK_TYPE) -> None:
        """Run the initial refresh and retain the scheduler registration."""
        self._unregister = unregister
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_on_stop
        )
        self.async_tick(dt_util.utcnow())

    async def _async_on_stop(self, _event: Event) -> None:
        self._unsub_stop = None
        await self.async_stop()

    async def async_stop(self) -> None:
        """Cancel scheduled work and close the pump connection."""
        if self._unregister:
            self._unregister()
            self._unregister = None
        if self._unsub_stop:
            self._unsub_stop()
            self._unsub_stop = None
        tasks = [task for task in self._tasks.values() if not task.done()]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if self._release_wp is not None:
            self._release_wp()
            self._release_wp = None

    @callback
    def async_set_mode(self, mode: str) -> None:
        """Update the mode immediately and persist it for the next boot."""
        self.mode = mode
        self._save()
        if self.priority_settings(HEAT_PUMP).rank:
            self._publish(wp=Target(0, "Warte auf nächsten Prioritätszyklus"))
        else:
            self._publish(**self.calculate_targets(dt_util.utcnow()))

    @callback
    def async_set_enabled(self, output: str, enabled: bool) -> None:
        """Allow or suspend writes for exactly one device."""
        self.enabled[output] = enabled
        self._save()
        status = "Warte auf nächsten Sendezyklus" if enabled else _DISABLED
        if output == HEAT_PUMP:
            self._publish(wp_write_status=status)
        else:
            if not enabled:
                self._elwa_confirmed_watts = 0
            self._publish(elwa_status=status, elwa_http_code=None)

    def _save(self) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry,
            options=dict(self._entry.options) | {"mode": self.mode, **self.enabled},
        )

    def priority_settings(self, output: str) -> PrioritySettings:
        """Get current priority settings without reloading the device."""
        return PrioritySettings.from_options(self._entry.options, output)

    def _permission_state(self, entity_id: str) -> str | None:
        state = self.hass.states.get(entity_id)
        if state is None or state.attributes.get("restored"):
            return None
        return state.state

    def calculate_targets(self, now: datetime) -> dict[str, Target]:
        """Read the input sensors before deciding what each device can receive."""
        changes = {}
        if self._wp is not None:
            changes["wp"] = heat_pump_target(
                self.hass.states,
                mode=self.mode,
                grid=self.grid_sensor,
                pv=self._pv,
                house=self._house,
                now=now,
            )
        if self._elwa is not None:
            changes["elwa"] = elwa_target(self.hass.states, self.grid_sensor)
        return changes

    def priority_requests(
        self,
        now: datetime,
        targets: dict[str, Target],
        elwa_power: float | None,
    ) -> list[PowerRequest]:
        """Describe the capacity currently available at each prioritized output."""
        requests = []
        for output, enabled in self.enabled.items():
            settings = self.priority_settings(output)
            if not settings.rank:
                continue
            limit = settings.power_limit
            recoverable = 0.0
            permission = (
                self._permission_state(settings.ready_sensor)
                if settings.ready_sensor
                else None
            )
            reserve_first = (
                output == HEAT_PUMP
                and enabled
                and self.mode != MODE_OFF
                and permission != STATE_OFF
            )
            pv_surplus = (
                targets[output]
                if output == HEAT_PUMP and self.mode == MODE_WITHOUT_BATTERY
                else None
            )
            reason = ""
            if not enabled:
                reason = _DISABLED
            elif settings.ready_sensor and permission != STATE_ON:
                reason = "Freigabesensor nicht aktiv → 0 W"
            elif output == ELWA:
                if elwa_power is None:
                    reason = "ELWA-Istleistung fehlt → 0 W"
                else:
                    recoverable = min(elwa_power, self._elwa_confirmed_watts)
            elif self.mode == MODE_OFF:
                reason = targets[output].status
            elif (raw := targets[output].raw_watts) is None or raw > REGISTER_MAX:
                reason = targets[output].status
            elif settings.power_sensor:
                measured, error = read_watts(
                    self.hass.states.get(settings.power_sensor), now
                )
                if measured is None or measured < 0:
                    reason = f"Wärmepumpen-Istleistung ungültig → 0 W ({error or settings.power_sensor})"
                else:
                    limit = floor(max(0, limit - measured))
            requests.append(
                PowerRequest(
                    (self.entry_id, output),
                    settings.rank,
                    limit,
                    available_again=recoverable,
                    pv_surplus=pv_surplus,
                    reason=reason,
                    reserve_first=reserve_first,
                )
            )
        return requests

    async def async_elwa_feedback(self) -> float | None:
        """Read actual power before using this ELWA in a shared budget."""
        if not (
            self._elwa
            and self.enabled[ELWA]
            and self.priority_settings(ELWA).rank
            and self._idle(ELWA)
        ):
            return None
        try:
            return await self._elwa.async_read_power()
        except TransportError:
            return None

    @callback
    def async_tick(
        self,
        now: datetime,
        allocations: dict[str, Target] | None = None,
        targets: dict[str, Target] | None = None,
    ) -> None:
        """Refresh source readings and start each device's work if idle."""
        targets = targets if targets is not None else self.calculate_targets(now)
        allocations = allocations or {}
        waiting = Target(0, "Warte auf nächsten Prioritätszyklus")
        if self._wp is not None and self.priority_settings(HEAT_PUMP).rank:
            targets[HEAT_PUMP] = allocations.get(HEAT_PUMP, waiting)
        elwa_priority = None
        if self._elwa is not None and self.priority_settings(ELWA).rank:
            elwa_priority = allocations.get(ELWA, waiting)
        self._publish(**targets, elwa_priority=elwa_priority)

        clock = self.hass.loop.time()
        read_due = clock >= self._next_register_read
        if (
            self._wp is not None
            and (self.enabled[HEAT_PUMP] or read_due)
            and self._idle(HEAT_PUMP)
        ):
            if read_due:
                self._next_register_read = clock + 30
            self._tasks[HEAT_PUMP] = self.hass.async_create_background_task(
                self._async_heat_pump(self._wp, read_due), f"{DOMAIN} Modbus"
            )
        if self._elwa is not None and self.enabled[ELWA] and self._idle(ELWA):
            self._tasks[ELWA] = self.hass.async_create_background_task(
                self._async_elwa(self._elwa), f"{DOMAIN} ELWA"
            )

    def _idle(self, output: str) -> bool:
        task = self._tasks.get(output)
        return task is None or task.done()

    async def _async_heat_pump(self, client: HeatPumpClient, read_due: bool) -> None:
        if self.enabled[HEAT_PUMP]:
            target = self.data.wp.watts
            assert target is not None
            try:
                await client.async_write(
                    target, device_id=self.wp_device_id, register=self.wp_register
                )
            except TransportError as err:
                status = str(err)
            else:
                status = f"Modbus bestätigt {target} W"
            if self.enabled[HEAT_PUMP]:
                self._publish(wp_write_status=status)

        if read_due:
            try:
                register = await client.async_read(
                    device_id=self.wp_device_id, register=self.wp_register
                )
            except TransportError as err:
                self._publish(register=None, register_status=str(err))
            else:
                self._publish(
                    register=register, register_status="Register zurückgelesen"
                )

    async def _async_elwa(self, client: ElwaClient) -> None:
        if not self.enabled[ELWA]:
            return
        prioritized = self.data.elwa_priority
        target = (prioritized or self.data.elwa).watts
        if prioritized is None:
            self._elwa_confirmed_watts = 0
        if target is None:
            self._publish(
                elwa_status=f"Ausgesetzt: {self.data.elwa.status}", elwa_http_code=None
            )
            return

        try:
            code = await client.async_send(target, absolute=prioritized is not None)
        except TransportError as err:
            if self.enabled[ELWA]:
                self._publish(elwa_status=str(err), elwa_http_code=None)
            return

        if 200 <= code < 300:
            if prioritized is not None and self.enabled[ELWA]:
                self._elwa_confirmed_watts = target
            changes = {
                "elwa_status": f"HTTP {code} · {target} W bestätigt",
                "elwa_last_response": dt_util.utcnow(),
            }
        else:
            changes = {"elwa_status": f"HTTP {code} · Anfrage fehlgeschlagen"}
        if self.enabled[ELWA]:
            self._publish(elwa_http_code=code, **changes)

    @callback
    def _publish(self, **changes) -> None:
        updated = replace(self.data, **changes)
        # A mode or switch change still needs to reach the entities if the
        # current calculations produce identical values.
        self.async_set_updated_data(updated)
