"""Bedroom entry: real HA rules, synthetic room, no device access."""

import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import Context, State
from homeassistant.helpers.entity import entity_sources
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed, mock_restore_cache

AUTO = "input_boolean.bedroom_auto_on_enabled"
MASTER = "input_boolean.automations_enabled"
ROOM = "binary_sensor.bedroom_occupancy"
MOTION = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
DOOR = "binary_sensor.myggbett_door_window_sensor_door"
LUX = "sensor.myggspray_wrlss_mtn_sensor_illuminance"
TV = "media_player.bedroom_sony_tv_remote"
PLUG = "switch.grillplats_plug"
TIMER = "timer.bedroom_occupancy_hold"
GROUP = "light.bedroom_lights"
BED, DESK = "light.bed_light", "light.desk_light"
MEMBERS = {"entity_id": [BED, DESK]}


@pytest.fixture
async def entry(hass, automations_yaml, configuration_yaml, light_service_calls):
    # Mirror a light group forwarding its service context to the actual lights.
    async def turn_on(call):
        light_service_calls.append(call)
        assert call.data["entity_id"] == [GROUP]
        for member in MEMBERS["entity_id"]:
            hass.states.async_set(member, "on", context=call.context)
        hass.states.async_set(GROUP, "on", MEMBERS, context=call.context)

    hass.services.async_register("light", "turn_on", turn_on)
    entity_sources(hass)[GROUP] = {"domain": "group"}
    flags = configuration_yaml["input_boolean"]
    for entity in (MASTER, AUTO):
        flags[entity.split(".")[1]]["initial"] = True
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": flags})
    for entity in (MOTION, DOOR, TV, PLUG, ROOM, BED, DESK):
        hass.states.async_set(entity, "off")
    hass.states.async_set(TIMER, "idle")
    hass.states.async_set(GROUP, "off", MEMBERS)
    hass.states.async_set(LUX, "5")
    sensors = [
        sensor for block in configuration_yaml["template"]
        for sensor in block.get("binary_sensor", [])
        if sensor["name"] == "Bedroom Door Lux Valid"
    ]
    assert len(sensors) == 1
    assert await async_setup_component(
        hass, "template", {"template": [{"binary_sensor": sensors}]}
    )
    await hass.async_block_till_done()
    assert hass.states.is_state("binary_sensor.bedroom_door_lux_valid", "on")
    ids = {"1773020624303", "1775000000004", "1773026091419"}
    rules = [a for a in automations_yaml if a["id"] in ids]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()
    return light_service_calls


@pytest.mark.parametrize("previous", ["on", "off"])
async def test_restore_auto_on(hass, configuration_yaml, previous):
    mock_restore_cache(hass, [State(AUTO, previous)])
    flags = configuration_yaml["input_boolean"]
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": flags})
    assert hass.states.is_state(AUTO, previous)


@pytest.mark.parametrize("signal", [MOTION, DOOR])
async def test_manual_off_lasts_until_vacancy(hass, entry, signal):
    hass.states.async_set(ROOM, "on")
    hass.states.async_set(BED, "on")
    await hass.async_block_till_done()
    hass.states.async_set(BED, "off", context=Context(user_id="user"))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    hass.states.async_set(signal, "on")
    await hass.async_block_till_done()
    assert not entry
    assert hass.states.is_state(AUTO, "off")

    hass.states.async_set(signal, "off")
    hass.states.async_set(ROOM, "off")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=59))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert [c.service for c in entry] == ["turn_off"]
    hass.states.async_set(MOTION, "on")
    await hass.async_block_till_done()
    assert [c.service for c in entry] == ["turn_off", "turn_on"]


@pytest.mark.parametrize("before,user,parent", [
    ("on", None, None), ("on", None, "automation"), ("on", "user", "automation"),
    ("unknown", "user", None), ("unavailable", "user", None),
])
async def test_unproven_last_off_does_not_disable_auto_on(hass, entry, before, user, parent):
    hass.states.async_set(ROOM, "on")
    hass.states.async_set(BED, before)
    await hass.async_block_till_done()
    hass.states.async_set(BED, "off", context=Context(user_id=user, parent_id=parent))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not entry


async def expire_door(hass, calls):
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=179))
    await asyncio.sleep(0.05)
    assert not any(c.service == "turn_off" for c in calls)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=181))
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)


@pytest.mark.parametrize("takeover", ["none", "user", "unknown", "both", "reopen"])
async def test_door_only_releases_owned_lights(hass, entry, takeover):
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.05)
    if takeover == "reopen":
        hass.states.async_set(DOOR, "off")
        hass.states.async_set(DOOR, "on")
    elif takeover != "none":
        context = Context(user_id="user" if takeover == "user" else None)
        hass.states.async_set(BED, "on", {"brightness": 215}, context=context)
        if takeover == "both":
            hass.states.async_set(DESK, "on", {"brightness": 180}, context=context)
    await expire_door(hass, entry)
    expected = {BED, DESK} if takeover in ("none", "reopen") else {DESK}
    targets = [set(c.data["entity_id"]) for c in entry if c.service == "turn_off"]
    assert targets == ([] if takeover == "both" else [expected])
    assert [c.service for c in entry].count("turn_on") == 1
    assert hass.states.is_state(AUTO, "on")


@pytest.mark.parametrize("entity,value", [
    (MOTION, "on"), (MOTION, "unknown"), (ROOM, "unavailable"), (TIMER, "active"),
    (TV, "on"), (TV, "unknown"), (TV, "unavailable"), (PLUG, "unavailable"), (LUX, "unknown"), (DOOR, "unavailable"),
    (MASTER, "off"), (AUTO, "off"), ("input_boolean.sleeping_mode", "on"),
    ("input_boolean.focus_mode", "on"), ("input_boolean.bedroom_sleep_override_active", "on"),
    ("input_boolean.bedroom_focus_override_active", "on"),
])
async def test_door_cleanup_cancelled_even_after_recovery(hass, entry, entity, value):
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.05)
    previous = hass.states.get(entity).state
    hass.states.async_set(entity, value)
    await asyncio.sleep(0.02)
    hass.states.async_set(entity, previous)
    await expire_door(hass, entry)
    assert [c.service for c in entry] == ["turn_on"]


async def test_door_leaves_existing_light_alone(hass, entry):
    hass.states.async_set(BED, "on", context=Context(user_id="user"))
    hass.states.async_set(DOOR, "on")
    await expire_door(hass, entry)
    assert not entry


async def test_real_entry_then_exit_uses_normal_vacancy_only(hass, entry):
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.05)
    hass.states.async_set(ROOM, "on")
    await asyncio.sleep(0.05)
    hass.states.async_set(ROOM, "off")
    await asyncio.sleep(0.05)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await asyncio.sleep(0.05)
    assert [c.data["entity_id"] for c in entry if c.service == "turn_off"] == [[GROUP]]
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=181))
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)
    assert [c.service for c in entry] == ["turn_on", "turn_off"]


async def test_motion_alone_never_arms_door_cleanup(hass, entry):
    hass.states.async_set(MOTION, "on")
    await asyncio.sleep(0.05)
    hass.states.async_set(MOTION, "off")
    await expire_door(hass, entry)
    assert [c.service for c in entry] == ["turn_on"]


@pytest.mark.parametrize("other", ["on", "unavailable", "unknown", None])
async def test_manual_off_requires_confirmed_last_member(hass, entry, other):
    hass.states.async_set(ROOM, "on")
    hass.states.async_set(BED, "on")
    if other is None:
        hass.states.async_remove(DESK)
    else:
        hass.states.async_set(DESK, other)
    await hass.async_block_till_done()
    hass.states.async_set(BED, "off", context=Context(user_id="user"))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")


@pytest.mark.parametrize("entity,value", [(MOTION, "unavailable"), (PLUG, "on"), (MASTER, "off")])
async def test_interruption_during_door_service(hass, entry, entity, value):
    async def delayed(call):
        entry.append(call)
        before = hass.states.get(entity).state
        hass.states.async_set(entity, value)
        await asyncio.sleep(0)
        hass.states.async_set(entity, before)
        hass.states.async_set(BED, "on", context=call.context)
        hass.states.async_set(GROUP, "on", MEMBERS, context=call.context)

    hass.services.async_register("light", "turn_on", delayed)
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.05)
    await expire_door(hass, entry)
    assert [c.service for c in entry] == ["turn_on"]


@pytest.mark.parametrize("change", ["cycle", "brightness"])
async def test_door_context_reused_by_new_report(hass, entry, change):
    # HA entities can retain a service context for several seconds.
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.05)
    original = entry[0].context
    if change == "cycle":
        hass.states.async_set(BED, "off", context=original)
    hass.states.async_set(BED, "on", {"brightness": 121}, context=original)
    await expire_door(hass, entry)
    assert [c.data["entity_id"] for c in entry if c.service == "turn_off"] == [[DESK]]


@pytest.mark.parametrize("entity,value", [(DOOR, "unavailable"), (LUX, "unknown"), (DOOR, "unknown"), (LUX, "unavailable")])
async def test_door_lux_outage_during_initial_service_cancels_cleanup(hass, entry, entity, value):
    async def interrupted(call):
        entry.append(call)
        previous = hass.states.get(entity).state
        hass.states.async_set(entity, value)
        await asyncio.sleep(0.02)
        hass.states.async_set(entity, previous)
        await asyncio.sleep(0.02)
        hass.states.async_set(BED, "on", context=call.context)
        hass.states.async_set(GROUP, "on", MEMBERS, context=call.context)
    hass.services.async_register("light", "turn_on", interrupted)
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.08)
    await expire_door(hass, entry)
    assert [c.service for c in entry] == ["turn_on"]


async def test_door_normal_close_and_lux_change_during_service_preserves_cleanup(hass, entry):
    async def ordinary(call):
        entry.append(call)
        hass.states.async_set(DOOR, "off")
        hass.states.async_set(LUX, "20")
        await asyncio.sleep(0.02)
        hass.states.async_set(BED, "on", context=call.context)
        hass.states.async_set(GROUP, "on", MEMBERS, context=call.context)
    hass.services.async_register("light", "turn_on", ordinary)
    hass.states.async_set(DOOR, "on")
    await asyncio.sleep(0.08)
    await expire_door(hass, entry)
    assert [c.service for c in entry] == ["turn_on", "turn_off"]
