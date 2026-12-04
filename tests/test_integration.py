"""Verify configuration and independent device control in Home Assistant."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType
from unittest.mock import Mock

import pytest
from aiohttp import ClientSession
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME, CONF_VERIFY_SSL, STATE_UNAVAILABLE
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
    CONF_WP_DEVICE_ID,
    CONF_WP_HOST,
    CONF_WP_PORT,
    CONF_WP_REGISTER,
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
    CONF_WP_HOST: "wp.example",
    CONF_WP_PORT: 502,
    CONF_ELWA_URL: "https://elwa.example",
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
        self.closed_modbus = []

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
    monkeypatch.setattr(
        AsyncModbusTcpClient,
        "close",
        lambda client: result.closed_modbus.append(client),
    )
    return result


def set_sources(hass):
    hass.states.async_set(GRID, "-1.5", {"unit_of_measurement": "kW"})
    hass.states.async_set(PV[0], "1.6", {"unit_of_measurement": "kW"})
    hass.states.async_set(PV[1], "750", {"unit_of_measurement": "W"})
    hass.states.async_set(HOUSE, "1000", {"unit_of_measurement": "W"})


async def connect(hass):
    """Load data saved by the original paired integration."""
    entry = ConfigEntry(
        data=SETTINGS,
        discovery_keys=MappingProxyType({}),
        domain=DOMAIN,
        minor_version=1,
        options={},
        source="user",
        subentries_data=None,
        title="PV-Überschussregelung",
        unique_id=None,
        version=1,
    )
    await hass.config_entries.async_add(entry)
    await asyncio.gather(*entry.runtime_data._tasks.values())
    return entry


async def device_form(hass, step):
    """Open the add-device menu and select a protocol."""
    menu = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert menu["type"] is FlowResultType.MENU
    form = await hass.config_entries.flow.async_configure(
        menu["flow_id"], {"next_step_id": step}
    )
    assert form["type"] is FlowResultType.FORM
    return form["flow_id"]


async def add_device(hass, step, setup):
    flow_id = await device_form(hass, step)
    result = await hass.config_entries.flow.async_configure(flow_id, setup)
    assert result["type"] is FlowResultType.CREATE_ENTRY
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


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_two_modbus_and_two_https_devices(hass, devices):
    set_sources(hass)
    other_grid = "sensor.other_grid"
    hass.states.async_set(other_grid, "-450", {"unit_of_measurement": "W"})
    first_wp = await add_device(
        hass, "modbus", {CONF_GRID_SENSOR: GRID, CONF_WP_HOST: "WP.EXAMPLE"}
    )
    second_wp = await add_device(
        hass,
        "modbus",
        {
            CONF_NAME: "Wärmepumpe Garage",
            CONF_GRID_SENSOR: other_grid,
            CONF_WP_HOST: "wp.example",
            CONF_WP_DEVICE_ID: 2,
            CONF_WP_REGISTER: 1400,
        },
    )
    first_elwa = await add_device(
        hass, "elwa", {CONF_GRID_SENSOR: GRID, CONF_ELWA_URL: "elwa.example"}
    )
    second_elwa = await add_device(
        hass,
        "elwa",
        {
            CONF_GRID_SENSOR: other_grid,
            CONF_ELWA_URL: "https://other-elwa.example:8443/control.html",
            CONF_VERIFY_SSL: False,
        },
    )
    assert first_wp.runtime_data._wp is second_wp.runtime_data._wp
    assert second_wp.title == "Wärmepumpe Garage"
    assert entity(hass, first_wp, "sensor", "elwa_http") is None
    assert entity(hass, first_elwa, "select", "wp_mode") is None
    assert devices.modbus_writes == devices.http_requests == []
    assert devices.reads == [(1000, 1, 1), (1400, 1, 2)]
    second_register = hass.states.get(entity(hass, second_wp, "sensor", "wp_register"))
    assert second_register.attributes["register"] == 1400
    assert second_register.attributes["device_id"] == 2
    assert "1400" in second_register.name

    devices.modbus_wait = asyncio.Event()
    for entry, output in (
        (first_wp, HEAT_PUMP),
        (second_wp, HEAT_PUMP),
        (first_elwa, ELWA),
        (second_elwa, ELWA),
    ):
        await call(hass, entity(hass, entry, "switch", f"{output}_output"), "turn_on")
        entry.runtime_data.async_tick(dt_util.utcnow())

    await asyncio.gather(
        first_elwa.runtime_data._tasks[ELWA], second_elwa.runtime_data._tasks[ELWA]
    )
    assert devices.modbus_writes == [(1000, 1500, 1)]
    assert devices.http_requests == [
        ("https://elwa.example/control.html", {"pid_power": "1500"}, True, False),
        (
            "https://other-elwa.example:8443/control.html",
            {"pid_power": "450"},
            False,
            False,
        ),
    ]
    devices.modbus_wait.set()
    await asyncio.gather(
        first_wp.runtime_data._tasks[HEAT_PUMP],
        second_wp.runtime_data._tasks[HEAT_PUMP],
    )
    assert devices.modbus_writes == [(1000, 1500, 1), (1400, 450, 2)]

    assert await hass.config_entries.async_unload(first_wp.entry_id)
    assert devices.closed_modbus == []
    await tick(second_wp.runtime_data)
    assert devices.modbus_writes[-1] == (1400, 450, 2)
    assert await hass.config_entries.async_unload(second_wp.entry_id)
    assert len(devices.closed_modbus) == 1


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_reject_duplicate_targets_and_keep_legacy_controls(hass, devices):
    set_sources(hass)
    legacy = await connect(hass)
    old_switch = entity(hass, legacy, "switch", "wp_output")
    await call(hass, old_switch, "turn_on")
    for step, setup in (
        ("modbus", {CONF_GRID_SENSOR: GRID, CONF_WP_HOST: "WP.EXAMPLE."}),
        (
            "elwa",
            {
                CONF_GRID_SENSOR: GRID,
                CONF_ELWA_URL: "https://elwa.example:443/control.html",
            },
        ),
    ):
        flow_id = await device_form(hass, step)
        result = await hass.config_entries.flow.async_configure(flow_id, setup)
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    flow_id = await device_form(hass, "elwa")
    result = await hass.config_entries.flow.async_configure(
        flow_id, {CONF_GRID_SENSOR: GRID, CONF_ELWA_URL: "http://other.example"}
    )
    assert result["errors"] == {CONF_ELWA_URL: "invalid_address"}
    additional = await add_device(
        hass, "elwa", {CONF_GRID_SENSOR: GRID, CONF_ELWA_URL: "https://other.example"}
    )
    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": additional.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], {CONF_GRID_SENSOR: GRID, CONF_ELWA_URL: "https://elwa.example"}
    )
    assert result["reason"] == "already_configured"

    form = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": legacy.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        form["flow_id"], SETTINGS | {CONF_WP_DEVICE_ID: 3}
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entity(hass, legacy, "switch", "wp_output") == old_switch
    assert hass.states.get(old_switch).state == "on"
    assert legacy.runtime_data.wp_device_id == 3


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
