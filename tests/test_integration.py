"""Verify configuration and independent device control in Home Assistant."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from unittest.mock import Mock

import pytest
from aiohttp import ClientSession
from homeassistant.const import CONF_VERIFY_SSL, STATE_UNAVAILABLE
from homeassistant.core import State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry
from homeassistant.util import dt as dt_util
from pymodbus.client import AsyncModbusTcpClient

from custom_components.pv_surplus_control.calculation import (
    elwa_target,
    heat_pump_target,
)
from custom_components.pv_surplus_control.const import (
    CONF_ELWA_URL,
    CONF_GRID_SENSOR,
    CONF_HOUSE_SENSOR,
    CONF_PV_SENSORS,
    CONF_WP_HOST,
    CONF_WP_PORT,
    DOMAIN,
    ELWA,
    HEAT_PUMP,
    MODE_EXPORT,
    MODE_OFF,
    MODE_WITHOUT_BATTERY,
)

GRID = "sensor.test_grid"
PV = ("sensor.test_solar", "sensor.test_other_solar")
HOUSE = "sensor.test_house"
SETTINGS = {
    CONF_GRID_SENSOR: GRID,
    CONF_PV_SENSORS: list(PV),
    CONF_HOUSE_SENSOR: HOUSE,
    CONF_WP_HOST: "WP.EXAMPLE",
    CONF_WP_PORT: 502,
    CONF_ELWA_URL: "https://elwa.example:443/control.html",
    CONF_VERIFY_SSL: False,
}


@dataclass
class Reply:
    """Provide just the status and registers consumed by the transport."""

    status: int = 200
    registers: tuple[int, ...] = ()
    exception_code: int = 0

    def isError(self):
        return self.exception_code != 0


class Devices:
    """Keep track of sent HTTP and Modbus commands."""

    def __init__(self):
        self.modbus_writes = []
        self.reads = []
        self.http_requests = []
        self.http_status = 200
        self.modbus_error = 0
        self.modbus_wait = None

    async def write(self, address, value, *, device_id):
        self.modbus_writes.append((address, value, device_id))
        if self.modbus_wait is not None:
            await self.modbus_wait.wait()
        return Reply(exception_code=self.modbus_error)

    async def read(self, address, *, count, device_id):
        self.reads.append((address, count, device_id))
        return Reply(registers=(777,))

    @asynccontextmanager
    async def get(self, url, **kwargs):
        self.http_requests.append(
            (url, kwargs["params"], kwargs["ssl"], kwargs["allow_redirects"])
        )
        yield Reply(status=self.http_status)


@pytest.fixture
def devices(monkeypatch):
    """Attach protocol doubles while exercising the real integration services."""
    result = Devices()
    monkeypatch.setattr(AsyncModbusTcpClient, "connected", property(lambda _: True))
    monkeypatch.setattr(
        AsyncModbusTcpClient,
        "write_register",
        lambda _, *a, **kw: result.write(*a, **kw),
    )
    monkeypatch.setattr(
        AsyncModbusTcpClient,
        "read_holding_registers",
        lambda _, *a, **kw: result.read(*a, **kw),
    )
    monkeypatch.setattr(ClientSession, "get", lambda _, *a, **kw: result.get(*a, **kw))
    return result


def set_sources(hass):
    hass.states.async_set(GRID, "-1.5", {"unit_of_measurement": "kW"})
    hass.states.async_set(PV[0], "1.6", {"unit_of_measurement": "kW"})
    hass.states.async_set(PV[1], "750", {"unit_of_measurement": "W"})
    hass.states.async_set(HOUSE, "1000", {"unit_of_measurement": "W"})


async def connect(hass):
    """Run the complete config flow in a HA instance."""
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert form["type"] is FlowResultType.FORM
    invalid = SETTINGS | {CONF_ELWA_URL: "http://elwa.example"}
    result = await hass.config_entries.flow.async_configure(form["flow_id"], invalid)
    assert result["errors"] == {CONF_ELWA_URL: "invalid_address"}
    result = await hass.config_entries.flow.async_configure(form["flow_id"], SETTINGS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_ELWA_URL] == "https://elwa.example"
    assert result["data"][CONF_WP_HOST] == "wp.example"
    await hass.async_block_till_done()
    entry = result["result"]
    await asyncio.gather(*entry.runtime_data._tasks.values())
    return entry


def entity(hass, entry, platform, key):
    return entity_registry.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{entry.entry_id}_{key}"
    )


async def call(hass, entity_id, service, **data):
    await hass.services.async_call(
        entity_id.split(".", 1)[0],
        service,
        {"entity_id": entity_id, **data},
        blocking=True,
    )


async def tick(controller):
    controller.async_tick(dt_util.utcnow())
    await asyncio.gather(*controller._tasks.values())


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_native_entities_and_independent_outputs(hass, devices):
    set_sources(hass)
    entry = await connect(hass)
    controller = entry.runtime_data
    wp_switch = entity(hass, entry, "switch", "wp_output")
    elwa_switch = entity(hass, entry, "switch", "elwa_output")
    wp_mode = entity(hass, entry, "select", "wp_mode")
    wp_target = entity(hass, entry, "sensor", "wp_target")
    wp_register = entity(hass, entry, "sensor", "wp_register")
    elwa_pid = entity(hass, entry, "sensor", "elwa_pid")
    http_status = entity(hass, entry, "sensor", "elwa_http")

    assert (
        hass.states.get(wp_switch).state == hass.states.get(elwa_switch).state == "off"
    )
    assert hass.states.get(wp_mode).state == MODE_EXPORT
    assert hass.states.get(wp_target).state == "1500"
    assert hass.states.get(wp_register).state == "777"
    assert hass.states.get(elwa_pid).state == "1500"
    assert devices.reads == [(1000, 1, 1)]
    assert devices.modbus_writes == devices.http_requests == []

    await call(hass, wp_switch, "turn_on")
    await call(hass, elwa_switch, "turn_on")
    await tick(controller)
    assert devices.modbus_writes[-1] == (1000, 1500, 1)
    assert devices.http_requests[-1] == (
        "https://elwa.example/control.html",
        {"pid_power": "1500"},
        False,
        False,
    )
    confirmed = hass.states.get(http_status).attributes["letzte_http_antwort"]
    assert confirmed

    await call(hass, wp_mode, "select_option", option=MODE_OFF)
    hass.states.async_set(GRID, "320.5", {"unit_of_measurement": "W"})
    await tick(controller)
    assert devices.modbus_writes[-1] == (1000, 0, 1)
    assert devices.http_requests[-1][1] == {"pid_power": "-320"}
    assert hass.states.get(wp_target).state == "0"

    await call(hass, wp_mode, "select_option", option=MODE_WITHOUT_BATTERY)
    devices.modbus_error = 2
    devices.http_status = 503
    confirmed = hass.states.get(http_status).attributes["letzte_http_antwort"]
    await tick(controller)
    assert devices.modbus_writes[-1] == (1000, 1350, 1)
    assert (
        "Modbus-Schreibfehler 2"
        in hass.states.get(wp_target).attributes["modbus_status"]
    )
    assert hass.states.get(http_status).attributes["http_statuscode"] == 503
    assert hass.states.get(http_status).attributes["letzte_http_antwort"] == confirmed

    hass.states.async_set(GRID, "unavailable")
    await tick(controller)
    assert len(devices.http_requests) == 3
    assert hass.states.get(elwa_pid).state == STATE_UNAVAILABLE
    assert devices.modbus_writes[-1] == (1000, 1350, 1)

    await call(hass, wp_switch, "turn_off")
    assert entry.options == {"mode": MODE_WITHOUT_BATTERY, HEAT_PUMP: False, ELWA: True}
    assert await hass.config_entries.async_reload(entry.entry_id)
    controller = entry.runtime_data
    await asyncio.gather(*controller._tasks.values())
    assert hass.states.get(wp_mode).state == MODE_WITHOUT_BATTERY
    assert hass.states.get(wp_switch).state == "off"
    assert hass.states.get(elwa_switch).state == "on"
    assert len(devices.modbus_writes) == 4


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_slow_modbus_does_not_block_or_duplicate_elwa(hass, devices):
    set_sources(hass)
    controller = (await connect(hass)).runtime_data
    controller.async_set_enabled(HEAT_PUMP, True)
    controller.async_set_enabled(ELWA, True)
    devices.modbus_wait = asyncio.Event()

    controller.async_tick(dt_util.utcnow())
    await controller._tasks[ELWA]
    assert devices.modbus_writes == [(1000, 1500, 1)]
    assert len(devices.http_requests) == 1
    assert not controller._tasks[HEAT_PUMP].done()

    controller.async_tick(dt_util.utcnow())
    await controller._tasks[ELWA]
    assert len(devices.modbus_writes) == 1
    assert len(devices.http_requests) == 2
    devices.modbus_wait.set()
    await controller._tasks[HEAT_PUMP]


@pytest.mark.parametrize(
    ("grid", "unit", "age", "restored", "wp", "elwa"),
    [
        ("-1.2345", "kW", 15, False, 1235, 1235),
        ("-1234.5", "W", 16, False, 0, 1235),
        ("-1234.5", "W", -1, False, 0, 1235),
        ("-1234.5", "W", 0, True, 0, None),
        ("-65535", "W", 0, False, 65535, 65535),
        ("-65535.1", "W", 0, False, 0, 65535),
        ("-300", "A", 0, False, 0, None),
        ("NaN", "W", 0, False, 0, None),
        ("400.5", "W", 0, False, 0, -400),
    ],
)
def test_raw_grid_conversion_and_wp_failsafe(grid, unit, age, restored, wp, elwa):
    now = dt_util.utcnow()
    state = State(
        GRID,
        grid,
        {"unit_of_measurement": unit, "restored": restored},
        last_reported=now - timedelta(seconds=age),
    )
    states = Mock()
    states.get.return_value = state
    assert (
        heat_pump_target(
            states, mode=MODE_EXPORT, grid=GRID, pv=(), house=None, now=now
        ).watts
        == wp
    )
    assert elwa_target(states, GRID).watts == elwa
