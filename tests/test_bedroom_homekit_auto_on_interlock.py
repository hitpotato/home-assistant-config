"""Integration regressions: manual HomeKit shutdown wins over automatic relighting."""

import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import Context
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

MASTER = "input_boolean.automations_enabled"
AUTO = "input_boolean.bedroom_auto_on_enabled"
ROOM = "binary_sensor.bedroom_occupancy"
MOTION = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
DOOR = "binary_sensor.myggbett_door_window_sensor_door"
TIMER = "timer.bedroom_occupancy_hold"
GROUP = "light.bedroom_lights"
MEMBERS = ["light.bed_light", "light.desk_light", "light.tv_light", "light.window_light"]
ATTRS = {"entity_id": MEMBERS}
F09 = "automation.bedroom_manual_lights_off_disables_auto_on"


async def drain():
    for _ in range(50):
        await asyncio.sleep(0)


@pytest.fixture
async def combined_room(hass, automations_yaml, configuration_yaml, light_service_calls, freezer):
    # The native schedule trigger is included, not manually invoked.
    freezer.move_to(dt_util.now().replace(hour=16, minute=29, second=58, microsecond=0))

    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    flags = configuration_yaml["input_boolean"]
    for entity in (MASTER, AUTO):
        flags[entity.split(".")[1]]["initial"] = True
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": flags})
    for entity in [ROOM, *MEMBERS]:
        hass.states.async_set(entity, "on")
    for entity in [MOTION, DOOR, "media_player.bedroom_sony_tv_remote", "switch.grillplats_plug"]:
        hass.states.async_set(entity, "off")
    hass.states.async_set(TIMER, "idle")
    hass.states.async_set(GROUP, "on", ATTRS)
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    sensors = [sensor for block in configuration_yaml["template"] for sensor in block.get("binary_sensor", [])
               if sensor["name"] == "Bedroom Door Lux Valid"]
    assert await async_setup_component(hass, "template", {"template": [{"binary_sensor": sensors}]})

    timer_calls = []
    async def start_timer(call):
        timer_calls.append(call)
    hass.services.async_register("timer", "start", start_timer)

    ids = {"1773020624303", "1775000000004", "1774000000000", "1773026091419"}
    rules = [rule for rule in automations_yaml if rule["id"] in ids]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()
    return light_service_calls, timer_calls, tick


def homekit_off(hass):
    ctx = Context()
    hass.bus.async_fire("homekit_state_change", {
        "entity_id": GROUP, "display_name": "Synthetic bedroom group",
        "service": "turn_off", "value": "Set state to False",
    }, context=ctx)
    return ctx


def report_off(hass, ctx, *, partial=False):
    for member in MEMBERS[:-1] if partial else MEMBERS:
        hass.states.async_set(member, "off", context=ctx)
    if not partial:
        hass.states.async_set(GROUP, "off", ATTRS, context=ctx)


def timer_finished(hass):
    hass.bus.async_fire("timer.finished", {"entity_id": TIMER})


@pytest.mark.parametrize("trigger", ["motion", "door", "schedule", "hold_timer"])
async def test_pending_homekit_off_blocks_only_automatic_relight(hass, combined_room, trigger):
    light_calls, timer_calls, tick = combined_room
    if trigger == "hold_timer":
        hass.states.async_set(MOTION, "on")
        await drain()
        assert not light_calls  # room is already lit
    ctx = homekit_off(hass)
    await drain()
    assert hass.states.get(F09).attributes["current"] == 1
    assert hass.states.is_state(AUTO, "on")
    await tick(0.01)
    report_off(hass, ctx, partial=(trigger == "schedule"))
    await drain()
    # The guard must handle both partial reports and the final 50ms intent drain.
    assert hass.states.get(F09).attributes["current"] == 1
    assert hass.states.is_state(AUTO, "on")
    if trigger == "motion":
        hass.states.async_set(MOTION, "on")
    elif trigger == "door":
        hass.states.async_set(DOOR, "on")
    elif trigger == "schedule":
        await tick(2.1)  # actual 16:30 schedule while the last lamp remains on
        report_off(hass, ctx)
    else:
        timer_finished(hass)
    await drain()
    assert not light_calls
    if trigger == "hold_timer":
        assert len(timer_calls) == 1  # restarting occupancy hold remains intact
    await tick(0.1)
    assert hass.states.is_state(AUTO, "off")


async def test_pending_homekit_off_preserves_proven_direct_user_group_on(hass, combined_room):
    light_calls, _, tick = combined_room
    ctx = homekit_off(hass)
    await drain()
    await tick(0.01)
    report_off(hass, ctx)
    await drain()
    assert hass.states.get(F09).attributes["current"] == 1
    assert hass.states.is_state(AUTO, "on")
    hass.states.async_set(GROUP, "on", ATTRS, context=Context(user_id="manual"))
    await drain()
    await tick(0.1)
    assert [call.service for call in light_calls] == ["turn_on"]
    assert hass.states.is_state(AUTO, "on")


async def test_1630_no_longer_restarts_auto_on_manager_without_ownership(hass, combined_room):
    light_calls, _, tick = combined_room
    assert hass.states.get(F09).attributes["current"] == 0
    await tick(2.1)
    # The schedule is now owned by the separate adaptive session controller.
    # Merely finding an already-lit group does not authorize a brightness change.
    assert light_calls == []


async def test_hold_timer_started_before_homekit_off_rechecks_before_relighting(hass, combined_room):
    light_calls, timer_calls, tick = combined_room
    hass.states.async_set(MOTION, "on")
    await drain()
    assert not light_calls

    started = asyncio.Event()
    release = asyncio.Event()
    async def blocked_timer_start(call):
        timer_calls.append(call)
        started.set()
        await release.wait()
    hass.services.async_register("timer", "start", blocked_timer_start)
    timer_finished(hass)
    await drain()
    assert started.is_set() and len(timer_calls) == 1
    ctx = homekit_off(hass)
    await drain()
    assert hass.states.get(F09).attributes["current"] == 1
    await tick(0.01)
    report_off(hass, ctx)
    await drain()
    assert hass.states.get(F09).attributes["current"] == 1
    assert hass.states.is_state(AUTO, "on")
    release.set()
    await drain()
    assert not light_calls
    await tick(0.1)
    assert hass.states.is_state(AUTO, "off")
