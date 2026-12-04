"""Schedule configured outputs and publish their calculated and confirmed states."""

import asyncio
import logging
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import dt as dt_util

from .calculation import Target, elwa_target, heat_pump_target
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
    MODES,
)
from .transport import ElwaClient, HeatPumpClient, TransportError

_LOGGER = logging.getLogger(__name__)
_DISABLED = "Ausgang deaktiviert"


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Live calculations and most recent transport results."""

    wp: Target = Target(0)
    elwa: Target = Target()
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
        self._grid = entry.data[CONF_GRID_SENSOR]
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
        self._unsub_tick: CALLBACK_TYPE | None = None
        self._unsub_stop: CALLBACK_TYPE | None = None

        self._refresh_targets(dt_util.utcnow())

    @callback
    def async_start(self) -> None:
        """Attach the five-second clock and run the initial read."""
        self._unsub_tick = async_track_time_interval(
            self.hass, self.async_tick, timedelta(seconds=5), cancel_on_shutdown=False
        )
        self._unsub_stop = self.hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STOP, self._async_on_stop
        )
        self.async_tick(dt_util.utcnow())

    async def _async_on_stop(self, _event: Event) -> None:
        self._unsub_stop = None
        await self.async_stop()

    async def async_stop(self) -> None:
        """Cancel scheduled work and close the pump connection."""
        if self._unsub_tick:
            self._unsub_tick()
            self._unsub_tick = None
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
        self._refresh_targets(dt_util.utcnow())

    @callback
    def async_set_enabled(self, output: str, enabled: bool) -> None:
        """Allow or suspend writes for exactly one device."""
        self.enabled[output] = enabled
        self._save()
        status = "Warte auf nächsten Sendezyklus" if enabled else _DISABLED
        if output == HEAT_PUMP:
            self._publish(wp_write_status=status)
        else:
            self._publish(elwa_status=status, elwa_http_code=None)

    def _save(self) -> None:
        self.hass.config_entries.async_update_entry(
            self._entry, options={"mode": self.mode, **self.enabled}
        )

    @callback
    def _refresh_targets(self, now: datetime) -> None:
        changes = {}
        if self._wp is not None:
            changes["wp"] = heat_pump_target(
                self.hass.states,
                mode=self.mode,
                grid=self._grid,
                pv=self._pv,
                house=self._house,
                now=now,
            )
        if self._elwa is not None:
            changes["elwa"] = elwa_target(self.hass.states, self._grid)
        self._publish(**changes)

    @callback
    def async_tick(self, _now: datetime) -> None:
        """Refresh source readings and start each device's work if idle."""
        self._refresh_targets(dt_util.utcnow())
        now = self.hass.loop.time()
        read_due = now >= self._next_register_read
        if (
            self._wp is not None
            and (self.enabled[HEAT_PUMP] or read_due)
            and self._idle(HEAT_PUMP)
        ):
            if read_due:
                self._next_register_read = now + 30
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
        target = self.data.elwa.watts
        if target is None:
            self._publish(
                elwa_status=f"Ausgesetzt: {self.data.elwa.status}", elwa_http_code=None
            )
            return

        try:
            code = await client.async_send(target)
        except TransportError as err:
            if self.enabled[ELWA]:
                self._publish(elwa_status=str(err), elwa_http_code=None)
            return

        if 200 <= code < 300:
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
