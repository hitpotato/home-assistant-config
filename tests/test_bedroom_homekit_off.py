"""F09: exercise the real HA automation with synthetic HomeKit/Matter events."""

import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import Context
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.helpers import floor_registry as fr, label_registry as lr
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

AUTO = "input_boolean.bedroom_auto_on_enabled"
MASTER = "input_boolean.automations_enabled"
ROOM = "binary_sensor.bedroom_occupancy"
SLEEP = "input_boolean.sleeping_mode"
FOCUS = "input_boolean.focus_mode"
SLEEP_LOCK = "input_boolean.bedroom_sleep_override_active"
FOCUS_LOCK = "input_boolean.bedroom_focus_override_active"
MOTION = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
DOOR = "binary_sensor.myggbett_door_window_sensor_door"
LUX = "sensor.myggspray_wrlss_mtn_sensor_illuminance"
TV = "media_player.bedroom_sony_tv_remote"
PLUG = "switch.grillplats_plug"
TIMER = "timer.bedroom_occupancy_hold"
GROUP = "light.bedroom_lights"
LAMPS = ["light.bed_light", "light.desk_light", "light.tv_light", "light.window_light"]
ATTRS = {"entity_id": LAMPS}
RULE = "automation.bedroom_manual_lights_off_disables_auto_on"


@pytest.fixture
async def homekit_room(hass, automations_yaml, configuration_yaml, light_service_calls):
    flags = configuration_yaml["input_boolean"]
    for entity in (MASTER, AUTO):
        flags[entity.split(".")[1]]["initial"] = True
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": flags})
    for entity in (ROOM, *LAMPS):
        hass.states.async_set(entity, "on")
    for entity in (MOTION, DOOR, TV, PLUG):
        hass.states.async_set(entity, "off")
    hass.states.async_set(TIMER, "idle")
    hass.states.async_set(GROUP, "on", ATTRS)
    hass.states.async_set(LUX, "5")
    ids = {"1773020624303", "1775000000004", "1773026091419"}
    rules = [rule for rule in automations_yaml if rule["id"] in ids]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()
    assert hass.states.is_state(RULE, "on")
    return light_service_calls


async def drain():
    for _ in range(30):
        await asyncio.sleep(0)


def bridge_event(hass, entity=GROUP, service="turn_off", context=None, value="Set state to False"):
    # HomeKit uses the same fresh, userless context for its event and service.
    context = context or Context()
    hass.bus.async_fire(
        "homekit_state_change",
        {"entity_id": entity, "display_name": "Synthetic accessory", "service": service, "value": value},
        context=context,
    )
    return context


def report_off(hass, context=None, *, members=LAMPS, group=True):
    for member in members:
        hass.states.async_set(member, "off", context=context)
    if group:
        hass.states.async_set(GROUP, "off", ATTRS, context=context)


@pytest.mark.parametrize("report", ["same_tick", "same_tick_anonymous", "delayed_anonymous", "brightness_zero"])
async def test_homekit_group_off_latches_after_complete_confirmation(hass, homekit_room, report):
    ctx = bridge_event(
        hass,
        value="Set state to 0, brightness at 0%" if report == "brightness_zero" else "Set state to False",
    )
    if report in ("same_tick", "same_tick_anonymous"):
        # A fast service can update state before the automation callback runs.
        report_off(hass, ctx if report == "same_tick" else Context())
    else:
        await drain()
        assert hass.states.is_state(AUTO, "on")
        assert hass.states.get(RULE).attributes["current"] == 1
        report_off(hass, members=LAMPS[:-1])
        await drain()
        # The group alone is not a substitute for the last actual device.
        assert hass.states.is_state(AUTO, "on")
        report_off(hass, members=LAMPS[-1:], group=False)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    assert not homekit_room  # the rule records intent, it doesn't control lights


async def test_homekit_latch_survives_motion_until_confirmed_vacancy(hass, homekit_room):
    report_off(hass, bridge_event(hass))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    hass.states.async_set(MOTION, "on")
    await hass.async_block_till_done()
    assert not homekit_room
    hass.states.async_set(MOTION, "off")
    hass.states.async_set(ROOM, "off")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=59))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    hass.states.async_set(ROOM, "on")
    hass.states.async_set(MOTION, "on")
    await hass.async_block_till_done()
    assert [call.service for call in homekit_room] == ["turn_off", "turn_on"]


@pytest.mark.parametrize("case", [
    "no_event", "wrong_target", "turn_on", "already_off", "replay_stale_context",
    "master_off", "master_unknown", "vacant", "sleep", "focus_unknown",
    "sleep_lock", "focus_lock_unknown",
])
async def test_only_fresh_explicit_bridge_group_off_can_latch(hass, homekit_room, case):
    false_gates = {
        "master_off": (MASTER, "off"),
        "master_unknown": (MASTER, "unknown"),
        "vacant": (ROOM, "off"),
        "sleep": (SLEEP, "on"),
        "focus_unknown": (FOCUS, "unknown"),
        "sleep_lock": (SLEEP_LOCK, "on"),
        "focus_lock_unknown": (FOCUS_LOCK, "unavailable"),
    }
    if case in false_gates:
        hass.states.async_set(*false_gates[case])
    ctx = Context()
    if case in ("already_off", "replay_stale_context"):
        report_off(hass, ctx)
        await hass.async_block_till_done()
    if case != "no_event":
        bridge_event(
            hass,
            entity=LAMPS[0] if case == "wrong_target" else GROUP,
            service="turn_on" if case == "turn_on" else "turn_off",
            context=ctx if case == "replay_stale_context" else None,
        )
    if case not in ("already_off", "replay_stale_context"):
        report_off(hass)  # anonymous Matter-like state update
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room


@pytest.mark.parametrize("feedback", ["unknown", "unavailable", "missing", "on", "group_on"])
async def test_homekit_incomplete_report_times_out_without_latch(hass, homekit_room, feedback):
    bridge_event(hass)
    await drain()
    report_off(hass, members=LAMPS[:-1], group=feedback != "group_on")
    if feedback == "missing":
        hass.states.async_remove(LAMPS[-1])
    else:
        hass.states.async_set(LAMPS[-1], "off" if feedback == "group_on" else feedback)
    await drain()
    assert hass.states.is_state(AUTO, "on")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=7))
    await hass.async_block_till_done()
    report_off(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room


@pytest.mark.parametrize("entity,state", [
    (ROOM, "off"), (MASTER, "off"), (MASTER, "unknown"), (SLEEP, "on"),
    (FOCUS, "unavailable"), (SLEEP_LOCK, "on"), (AUTO, "off"),
])
async def test_homekit_room_or_mode_edge_invalidates_pending_off(hass, homekit_room, entity, state):
    bridge_event(hass)
    await drain()
    original = hass.states.get(entity).state
    hass.states.async_set(entity, state)
    await drain()
    hass.states.async_set(entity, original)
    report_off(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room


@pytest.mark.parametrize("selector", [
    "group", "member", "toggle", "nested_group", "all", "device", "area", "floor", "label",
    "other_entity", "other_area", "brightness_zero",
])
async def test_competing_on_intent_is_scoped_to_bedroom(hass, homekit_room, selector):
    label = lr.async_get(hass).async_create("Bedroom bulb").label_id
    floor = fr.async_get(hass).async_create("Upstairs").floor_id
    area = ar.async_get(hass).async_create("Bedroom", floor_id=floor).id
    other_area = ar.async_get(hass).async_create("Office").id
    entry = MockConfigEntry(domain="matter")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("matter", "bed")}, name="Bed",
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area)
    registry = er.async_get(hass)
    hass.states.async_remove(LAMPS[0])
    record = registry.async_get_or_create(
        "light", "matter", "bed", config_entry=entry, device_id=device.id,
        suggested_object_id="bed_light",
    )
    assert record.entity_id == LAMPS[0]
    registry.async_update_entity(LAMPS[0], labels={label})
    hass.states.async_set(LAMPS[0], "on")
    hass.states.async_set("group.light_alias", "on", {"entity_id": [LAMPS[0]]})

    async def delayed_report(call):
        # Service intent arrives while the hardware contact is still pending.
        pass

    hass.services.async_register("light", "turn_on", delayed_report)
    hass.services.async_register("light", "toggle", delayed_report)
    bridge_event(hass)
    await drain()
    assert hass.states.get(RULE).attributes["current"] == 1
    targets = {
        "group": {"entity_id": GROUP},
        "member": {"entity_id": LAMPS[:1]},
        "toggle": {"entity_id": LAMPS[1]},
        "nested_group": {"entity_id": "group.light_alias"},
        "all": {"entity_id": "all"},
        "device": {"device_id": [device.id]},
        "area": {"area_id": area},
        "floor": {"floor_id": floor},
        "label": {"label_id": [label]},
        "other_entity": {"entity_id": "light.other"},
        "other_area": {"area_id": [other_area]},
        "brightness_zero": {"entity_id": GROUP},
    }
    await hass.services.async_call(
        "light", "toggle" if selector == "toggle" else "turn_on",
        {"brightness": 0} if selector == "brightness_zero" else {},
        target=targets[selector], context=Context(), blocking=True,
    )
    await drain()
    report_off(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off" if selector in {
        "other_entity", "other_area", "brightness_zero",
    } else "on")
    assert not homekit_room


@pytest.mark.parametrize("on_first", [True, False])
async def test_homekit_on_intent_concurrent_with_last_off_report(hass, homekit_room, on_first):
    bridge_event(hass)
    await drain()
    report_off(hass, members=LAMPS[:-1])

    def turn_on_intent():
        # On intent and the last report can reach HA in the same event-loop turn.
        hass.bus.async_fire(
            "call_service",
            {"domain": "light", "service": "turn_on", "service_data": {"entity_id": GROUP}},
            context=Context(),
        )

    if on_first:
        turn_on_intent()
    report_off(hass, members=LAMPS[-1:], group=False)
    if not on_first:
        turn_on_intent()
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room


async def test_homekit_partial_member_mapping_change_cannot_latch(hass, homekit_room):
    bridge_event(hass)
    await drain()
    report_off(hass, members=LAMPS[:-1], group=False)
    # Shrinking the group while the last bulb is still on isn't a confirmed shutdown.
    hass.states.async_set(GROUP, "off", {"entity_id": LAMPS[:-1]})
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room

async def test_homekit_on_intent_before_off_run_starts(hass, homekit_room):
    bridge_event(hass)
    hass.bus.async_fire(
        "call_service",
        {"domain": "light", "service": "turn_on", "service_data": {"entity_id": GROUP}},
        context=Context(),
    )
    await drain()
    report_off(hass)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room


async def test_already_confirmed_fast_off_can_be_superseded_in_same_turn(hass, homekit_room):
    report_off(hass, bridge_event(hass))
    hass.bus.async_fire(
        "call_service",
        {"domain": "light", "service": "turn_on", "service_data": {"entity_id": GROUP}},
        context=Context(),
    )
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room


async def test_rapid_mode_change_before_off_event_handler_is_not_a_fresh_baseline(hass, homekit_room):
    context = bridge_event(hass)
    hass.states.async_set(FOCUS, "on")
    hass.states.async_set(FOCUS, "off")
    report_off(hass, context)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    assert not homekit_room
