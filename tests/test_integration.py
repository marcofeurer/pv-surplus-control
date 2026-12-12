"""Verify configuration and independent device control in Home Assistant."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta
from types import MappingProxyType
from unittest.mock import Mock

import pytest
from aiohttp import ClientError, ClientSession
from homeassistant.components.config import device_registry as device_registry_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME, CONF_VERIFY_SSL, STATE_UNAVAILABLE
from homeassistant.core import State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry, entity_registry
from homeassistant.util import dt as dt_util
from pymodbus.client import AsyncModbusTcpClient

from custom_components.pv_surplus_control import _SCHEDULER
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
    device_identifier,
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
    payload: dict | None = None

    def isError(self):
        return self.exception_code != 0

    def raise_for_status(self):
        if self.status >= 400:
            raise ClientError("Test status request failed")

    async def json(self, *, content_type):
        assert content_type is None
        return self.payload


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
        self.elwa_feedback = {"power": 0}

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
        if url.endswith("/data.jsn"):
            yield Reply(payload=self.elwa_feedback)
            return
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


def configured_device(registry, entry, output):
    return next(
        device
        for device in device_registry.async_entries_for_config_entry(
            registry, entry.entry_id
        )
        if device_identifier(entry.entry_id, output) in device.identifiers
    )


async def delete_device(hass, hass_ws_client, entry, output):
    """Use the same authenticated removal command as the device UI."""
    registry = device_registry.async_get(hass)
    device = configured_device(registry, entry, output)
    assert entry.supports_remove_device

    device_registry_api.async_setup(hass)
    ws = await hass_ws_client()
    await ws.send_json(
        {
            "id": 1,
            "type": "config/device_registry/remove_config_entry",
            "config_entry_id": entry.entry_id,
            "device_id": device.id,
        }
    )
    result = await ws.receive_json()
    assert result["success"], result
    await hass.async_block_till_done()
    assert registry.async_get(device.id) is None
    assert entity(hass, entry, "switch", f"{output}_output") is None


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(
    ("step", "output", "connection", "protocol_history"),
    [
        ("elwa", ELWA, {CONF_ELWA_URL: "elwa.example"}, "http_requests"),
        ("modbus", HEAT_PUMP, {CONF_WP_HOST: "wp.example"}, "modbus_writes"),
    ],
)
async def test_delete_standalone_device_removes_entry(
    hass, hass_ws_client, devices, step, output, connection, protocol_history
):
    set_sources(hass)
    settings = {CONF_GRID_SENSOR: GRID, **connection}
    entry = await add_device(hass, step, settings)
    await call(hass, entity(hass, entry, "switch", f"{output}_output"), "turn_on")
    await tick(entry.runtime_data)
    commands = getattr(devices, protocol_history)
    assert commands

    await delete_device(hass, hass_ws_client, entry, output)
    assert hass.config_entries.async_get_entry(entry.entry_id) is None
    await hass.data[_SCHEDULER].async_run_cycle()
    assert len(commands) == 1
    await add_device(hass, step, settings)


@pytest.mark.usefixtures("enable_custom_integrations")
@pytest.mark.parametrize(("removed", "kept"), [(HEAT_PUMP, ELWA), (ELWA, HEAT_PUMP)])
async def test_delete_one_device_from_legacy_pair(
    hass, hass_ws_client, devices, removed, kept
):
    set_sources(hass)
    entry = await connect(hass)
    await priority_options(hass, entry, wp_priority=1, elwa_priority=2)
    old_switch = entity(hass, entry, "switch", f"{kept}_output")
    registry = device_registry.async_get(hass)
    kept_device = configured_device(registry, entry, kept)
    for output in (HEAT_PUMP, ELWA):
        await call(hass, entity(hass, entry, "switch", f"{output}_output"), "turn_on")
    await run_shared_cycle(hass, entry)

    await delete_device(hass, hass_ws_client, entry, removed)
    assert hass.config_entries.async_get_entry(entry.entry_id) is entry
    assert CONF_GRID_SENSOR in entry.data
    assert (CONF_WP_HOST in entry.data) == (kept == HEAT_PUMP)
    assert (CONF_ELWA_URL in entry.data) == (kept == ELWA)
    assert entry.runtime_data.enabled == {kept: True}
    assert f"{removed}_priority" not in entry.options
    assert entry.options[f"{kept}_priority"] == (1 if kept == HEAT_PUMP else 2)
    current = registry.async_get(kept_device.id)
    assert current is not None and current.name == kept_device.name
    assert entity(hass, entry, "switch", f"{kept}_output") == old_switch

    devices.modbus_writes.clear()
    devices.http_requests.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await run_shared_cycle(hass, entry)
    assert bool(devices.modbus_writes) == (kept == HEAT_PUMP)
    assert bool(devices.http_requests) == (kept == ELWA)
    assert entity(hass, entry, "switch", f"{removed}_output") is None


async def priority_options(hass, entry, **settings):
    form = await hass.config_entries.options.async_init(entry.entry_id)
    return await hass.config_entries.options.async_configure(form["flow_id"], settings)


async def run_shared_cycle(hass, *entries):
    await hass.data[_SCHEDULER].async_run_cycle()
    await asyncio.gather(
        *(job for entry in entries for job in entry.runtime_data._tasks.values())
    )


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_prioritized_pair_with_feedback_and_power_limit(hass, devices):
    set_sources(hass)
    pair = await connect(hass)
    wp_switch = entity(hass, pair, "switch", "wp_output")
    elwa_switch = entity(hass, pair, "switch", "elwa_output")
    await call(hass, wp_switch, "turn_on")
    await call(hass, elwa_switch, "turn_on")
    settings = {
        "wp_priority": 1,
        "wp_power_limit": 1000,
        "elwa_priority": 2,
        "elwa_power_limit": 1200,
    }
    result = await priority_options(hass, pair, **settings)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert pair.options[HEAT_PUMP] and pair.options[ELWA]
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 1000, 1)
    assert devices.http_requests[-1][1] == {"power": "500"}
    http = entity(hass, pair, "sensor", "elwa_http")
    assert hass.states.get(http).attributes["sollwert_w"] == 500

    # The ELWA already consumes 500 W, so the grid meter only sees 1000 W.
    devices.elwa_feedback = {"power_elwa2": 500}
    hass.states.async_set(GRID, "-1000", {"unit_of_measurement": "W"})
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 1000, 1)
    assert devices.http_requests[-1][1] == {"power": "500"}

    result = await priority_options(
        hass, pair, **(settings | {"wp_priority": 2, "elwa_priority": 1})
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 300, 1)
    assert devices.http_requests[-1][1] == {"power": "1200"}

    # A stale grid measurement clears both commands even with valid ELWA feedback.
    hass.states.async_set(GRID, "unavailable")
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 0, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}
    assert "Messwert ungültig" in hass.states.get(http).attributes["regelstatus"]


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_battery_charging_does_not_block_prioritized_heat_pump(hass, devices):
    set_sources(hass)
    hass.states.async_set(GRID, "-500", {"unit_of_measurement": "W"})
    wp = await add_device(
        hass,
        "modbus",
        {
            CONF_GRID_SENSOR: GRID,
            CONF_WP_HOST: "wp.example",
            CONF_PV_SENSORS: list(PV),
            CONF_HOUSE_SENSOR: HOUSE,
        },
    )
    elwa = await add_device(
        hass, "elwa", {CONF_GRID_SENSOR: GRID, CONF_ELWA_URL: "elwa.example"}
    )
    await priority_options(hass, wp, wp_priority=1, wp_power_limit=2000)
    await priority_options(hass, elwa, elwa_priority=2)
    await call(hass, entity(hass, wp, "switch", "wp_output"), "turn_on")
    await call(hass, entity(hass, elwa, "switch", "elwa_output"), "turn_on")
    wp_mode = entity(hass, wp, "select", "wp_mode")
    await call(hass, wp_mode, "select_option", option=MODE_OFF)
    await run_shared_cycle(hass, wp, elwa)
    assert devices.http_requests[-1][1] == {"power": "500"}

    # The heater is still drawing 500 W and the battery takes the rest.
    devices.elwa_feedback = {"power": 500}
    hass.states.async_set(HOUSE, "1500", {"unit_of_measurement": "W"})
    hass.states.async_set(GRID, "0", {"unit_of_measurement": "W"})
    await call(hass, wp_mode, "select_option", option=MODE_WITHOUT_BATTERY)
    await run_shared_cycle(hass, wp, elwa)
    assert devices.modbus_writes[-1] == (1000, 1350, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}

    # With the heater off, charging still leaves no export for the grid meter.
    devices.elwa_feedback = {"power": 0}
    hass.states.async_set(HOUSE, "1000", {"unit_of_measurement": "W"})
    await run_shared_cycle(hass, wp, elwa)
    assert devices.modbus_writes[-1] == (1000, 1350, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}

    hass.states.async_set(GRID, "unavailable")
    await run_shared_cycle(hass, wp, elwa)
    assert devices.modbus_writes[-1] == (1000, 1350, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}
    target = hass.states.get(entity(hass, wp, "sensor", "wp_target"))
    assert target.attributes["quellen"] == [*PV, HOUSE]

    hass.states.async_set(GRID, "-500", {"unit_of_measurement": "W"})
    hass.states.async_set(HOUSE, "unavailable")
    await run_shared_cycle(hass, wp, elwa)
    assert devices.modbus_writes[-1] == (1000, 0, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}

    await call(hass, wp_mode, "select_option", option=MODE_OFF)
    await run_shared_cycle(hass, wp, elwa)
    assert devices.http_requests[-1][1] == {"power": "500"}


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_prioritized_devices_share_overlapping_pv_and_export(hass, devices):
    set_sources(hass)
    pair = await connect(hass)
    await call(hass, entity(hass, pair, "switch", "wp_output"), "turn_on")
    await call(hass, entity(hass, pair, "switch", "elwa_output"), "turn_on")
    await call(
        hass,
        entity(hass, pair, "select", "wp_mode"),
        "select_option",
        option=MODE_WITHOUT_BATTERY,
    )
    await priority_options(
        hass, pair, wp_priority=1, wp_power_limit=1500, elwa_priority=2
    )
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 1350, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}
    http = entity(hass, pair, "sensor", "elwa_http")
    assert "Wärmepumpe" in hass.states.get(http).attributes["regelstatus"]

    # Meeting the heat pump's reservation exactly leaves the heater at zero.
    hass.states.async_set(HOUSE, "850", {"unit_of_measurement": "W"})
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 1500, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}

    hass.states.async_set(HOUSE, "550", {"unit_of_measurement": "W"})
    hass.states.async_set(GRID, "-1800", {"unit_of_measurement": "W"})
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 1500, 1)
    assert devices.http_requests[-1][1] == {"power": "300"}

    hass.states.async_set(HOUSE, "1000", {"unit_of_measurement": "W"})
    hass.states.async_set(GRID, "-1500", {"unit_of_measurement": "W"})
    await run_shared_cycle(hass, pair)
    assert devices.modbus_writes[-1] == (1000, 1350, 1)
    assert devices.http_requests[-1][1] == {"power": "0"}

    await priority_options(
        hass, pair, wp_priority=2, elwa_priority=1, elwa_power_limit=500
    )
    await run_shared_cycle(hass, pair)
    assert devices.http_requests[-1][1] == {"power": "500"}
    assert devices.modbus_writes[-1] == (1000, 850, 1)


@pytest.mark.usefixtures("enable_custom_integrations")
async def test_independent_groups_and_devices_without_permission(hass, devices):
    set_sources(hass)
    second_grid = "sensor.second_grid"
    hass.states.async_set(second_grid, "-0.9", {"unit_of_measurement": "kW"})
    hass.states.async_set("sensor.wp_power", "400", {"unit_of_measurement": "W"})
    hass.states.async_set("binary_sensor.wp_allowed", "on")
    wp = await add_device(
        hass, "modbus", {CONF_GRID_SENSOR: GRID, CONF_WP_HOST: "wp.example"}
    )
    first = await add_device(
        hass, "elwa", {CONF_GRID_SENSOR: GRID, CONF_ELWA_URL: "first-elwa.example"}
    )
    second = await add_device(
        hass,
        "elwa",
        {CONF_GRID_SENSOR: second_grid, CONF_ELWA_URL: "second-elwa.example"},
    )
    result = await priority_options(hass, wp, wp_priority=1, wp_power_sensor=GRID)
    assert result["errors"] == {"wp_power_sensor": "power_sensor_is_grid"}
    await priority_options(
        hass,
        wp,
        wp_priority=1,
        wp_power_limit=1000,
        wp_power_sensor="sensor.wp_power",
        wp_ready_sensor="binary_sensor.wp_allowed",
    )
    for entry in (first, second):
        await priority_options(hass, entry, elwa_priority=2)
        await call(hass, entity(hass, entry, "switch", "elwa_output"), "turn_on")
    await call(hass, entity(hass, wp, "switch", "wp_output"), "turn_on")
    await run_shared_cycle(hass, wp, first, second)
    assert devices.modbus_writes[-1] == (1000, 600, 1)
    assert [request[1] for request in devices.http_requests[-2:]] == [
        {"power": "900"},
        {"power": "900"},
    ]

    for sensor, restored_value in (
        ("sensor.wp_power", "400"),
        ("binary_sensor.wp_allowed", "on"),
    ):
        attributes = hass.states.get(sensor).attributes
        hass.states.async_set(sensor, "unavailable", attributes)
        await run_shared_cycle(hass, wp, first, second)
        assert devices.modbus_writes[-1] == (1000, 0, 1)
        assert [request[1] for request in devices.http_requests[-2:]] == [
            {"power": "0"},
            {"power": "900"},
        ]
        hass.states.async_set(sensor, restored_value, attributes)

    hass.states.async_set("binary_sensor.wp_allowed", "off")
    await run_shared_cycle(hass, wp, first, second)
    assert devices.modbus_writes[-1] == (1000, 0, 1)
    assert [request[1] for request in devices.http_requests[-2:]] == [
        {"power": "1500"},
        {"power": "900"},
    ]

    devices.elwa_feedback = {"power": "unknown"}
    await run_shared_cycle(hass, wp, first, second)
    assert [request[1] for request in devices.http_requests[-2:]] == [
        {"power": "0"},
        {"power": "0"},
    ]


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
