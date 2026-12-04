"""Run one allocation cycle for all configured surplus outputs."""

import asyncio
from collections import defaultdict
from datetime import datetime, timedelta

from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util

from .calculation import Target, read_watts
from .const import DOMAIN, ELWA
from .controller import SurplusController
from .priority import PowerRequest, allocate_surplus


class SurplusScheduler:
    """Snapshot feedback, allocate by grid sensor and dispatch the results."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._controllers: dict[str, SurplusController] = {}
        self._unsubscribe: CALLBACK_TYPE | None = None
        self._task: asyncio.Task[None] | None = None

    @callback
    def async_add(self, controller: SurplusController) -> CALLBACK_TYPE:
        """Include this controller and start the timer for the first device."""
        self._controllers[controller.entry_id] = controller
        if self._unsubscribe is None:
            self._unsubscribe = async_track_time_interval(
                self.hass,
                self._async_schedule,
                timedelta(seconds=5),
                cancel_on_shutdown=False,
            )

        @callback
        def remove() -> None:
            del self._controllers[controller.entry_id]
            if not self._controllers and self._unsubscribe is not None:
                self._unsubscribe()
                self._unsubscribe = None
                if self._task is not None:
                    self._task.cancel()
                    self._task = None

        return remove

    @callback
    def _async_schedule(self, _now: datetime) -> None:
        if self._task is None or self._task.done():
            self._task = self.hass.async_create_background_task(
                self.async_run_cycle(), f"{DOMAIN} surplus allocation"
            )

    async def async_run_cycle(self) -> None:
        """Calculate all targets from a shared observation before sending."""
        active = tuple(self._controllers.values())
        heaters = [
            controller
            for controller in active
            if controller.enabled.get(ELWA) and controller.priority_settings(ELWA).rank
        ]
        feedback = dict(
            zip(
                heaters,
                await asyncio.gather(*(item.async_elwa_feedback() for item in heaters)),
                strict=True,
            )
        )

        now = dt_util.utcnow()
        targets: dict[SurplusController, dict[str, Target]] = {}
        groups: dict[str, list[PowerRequest]] = defaultdict(list)
        for controller in active:
            if self._controllers.get(controller.entry_id) is not controller:
                continue
            targets[controller] = raw = controller.calculate_targets(now)
            requests = controller.priority_requests(now, raw, feedback.get(controller))
            if requests:
                groups[controller.grid_sensor].extend(requests)

        allocations: dict[str, dict[str, Target]] = defaultdict(dict)
        for grid, requests in groups.items():
            watts, error = read_watts(self.hass.states.get(grid), now)
            for (entry_id, output), target in allocate_surplus(
                grid, watts, error, requests
            ).items():
                allocations[entry_id][output] = target

        for controller, raw in targets.items():
            controller.async_tick(now, allocations.get(controller.entry_id), raw)
