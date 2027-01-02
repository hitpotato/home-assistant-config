"""Exercise real HA runtime, not just rendered brightness expressions."""
import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import Context
from homeassistant.helpers.entity import entity_sources
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

MASTER = "input_boolean.automations_enabled"
AUTO = "input_boolean.bedroom_auto_on_enabled"
SLEEP = "input_boolean.sleeping_mode"
FOCUS = "input_boolean.focus_mode"
ROOM = "binary_sensor.bedroom_occupancy"
MOTION = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
DOOR = "binary_sensor.myggbett_door_window_sensor_door"
LUX = "sensor.myggspray_wrlss_mtn_sensor_illuminance"
GROUP = "light.bedroom_lights"
MEMBERS = ["light.bed_light", "light.desk_light", "light.tv_light", "light.window_light"]
F09 = "automation.bedroom_manual_lights_off_disables_auto_on"
MANAGER = "automation.bedroom_auto_on_manager"
SESSION = "automation.bedroom_adaptive_brightness_session"


async def drain():
    for _ in range(80):
        await asyncio.sleep(0)


async def setup_room(hass, automations_yaml, input_boolean_service_calls, occupied=True, producer=None, block_initial=None):
    for entity, state in {
        MASTER: "on", AUTO: "off" if producer == "wake" else "on",
        SLEEP: "on" if producer == "wake" else "off", FOCUS: "off",
        "input_boolean.bedroom_sleep_override_active": "on" if producer == "wake" else "off",
        "input_boolean.bedroom_auto_on_restore_state": "on",
        "input_boolean.bedroom_focus_override_active": "off",
        ROOM: "on" if occupied else "off", MOTION: "on" if producer in ("hold", "wake") else "off", DOOR: "off",
        "binary_sensor.bedroom_door_lux_valid": "on",
        "media_player.bedroom_sony_tv_remote": "off",
        "switch.grillplats_plug": "off", "timer.bedroom_occupancy_hold": "idle",
        LUX: "11", **{member: "off" for member in MEMBERS},
    }.items():
        hass.states.async_set(entity, state)
    entity_sources(hass)[GROUP] = {"domain": "group"}
    hass.states.async_set(GROUP, "off", {"entity_id": MEMBERS})
    calls = []

    async def set_lights(call, state):
        requested = call.data["entity_id"]
        requested = [requested] if isinstance(requested, str) else list(requested)
        calls.append((call.service, requested, dict(call.data)))
        if state == "on" and GROUP in requested and block_initial and not block_initial["started"].is_set():
            block_initial["started"].set()
            await block_initial["release"].wait()
        targets = MEMBERS if GROUP in requested else requested
        for target in targets:
            attrs = dict(hass.states.get(target).attributes)
            if state == "on":
                if "brightness_pct" in call.data:
                    attrs["brightness"] = round(int(call.data["brightness_pct"]) * 255 / 100)
                if "color_temp_kelvin" in call.data:
                    attrs["color_temp_kelvin"] = int(call.data["color_temp_kelvin"])
                    attrs["color_mode"] = "color_temp"
            hass.states.async_set(target, state, attrs, context=call.context)
        hass.states.async_set(
            GROUP, "on" if any(hass.states.is_state(m, "on") for m in MEMBERS) else "off",
            {"entity_id": MEMBERS}, context=call.context,
        )

    async def on(call):
        await set_lights(call, "on")

    async def off(call):
        await set_lights(call, "off")

    hass.services.async_register("light", "turn_on", on)
    hass.services.async_register("light", "turn_off", off)
    ids = {"1773020624303", "1775000000004", "1775000000007"}
    if producer == "hold":
        ids.add("1774000000000")

        async def timer_start(_call):
            hass.states.async_set("timer.bedroom_occupancy_hold", "active")

        hass.services.async_register("timer", "start", timer_start)
    elif producer == "wake":
        ids.add("1773033168449")
    rules = [rule for rule in automations_yaml if rule["id"] in ids]
    assert len(rules) == len(ids)
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()
    return calls


async def tick(hass, freezer, seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    await drain()


async def start_session(hass, freezer, calls, baseline=20):
    hass.states.async_set(MOTION, "on")
    await drain()
    assert len(calls) == 1 and calls[0][2]["brightness_pct"] == 85
    assert hass.states.get(SESSION).attributes["current"] == 1
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 10)
    hass.states.async_set(LUX, str(baseline))
    await drain()
    await tick(hass, freezer, 20.1)
    assert hass.states.get(SESSION).attributes["current"] == 1


@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_cloud_once_then_1630_color_only(hass, automations_yaml, input_boolean_service_calls, freezer):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    await start_session(hass, freezer, calls)
    # Quiet desk work: retained occupancy, not raw motion, is the safety signal.
    hass.states.async_set(MOTION, "off")
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 179)
    assert len(calls) == 1
    await tick(hass, freezer, 1.1)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 2
    service, targets, data = calls[-1]
    assert service == "turn_on" and sorted(targets) == sorted(MEMBERS)
    assert data["brightness_pct"] == 100 and data["transition"] == 10
    assert "color_temp_kelvin" not in data
    await tick(hass, freezer, 10.1)
    # A recovered daylight reading cannot automatically dim the room.
    hass.states.async_set(LUX, "30")
    await drain()
    await tick(hass, freezer, 181)
    assert len(calls) == 2
    next_evening = dt_util.now().replace(hour=16, minute=30, second=0, microsecond=0)
    await tick(hass, freezer, (next_evening - dt_util.now()).total_seconds() + 0.1)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 3
    assert sorted(calls[-1][1]) == sorted(MEMBERS)
    assert calls[-1][2]["color_temp_kelvin"] == 3700
    assert "brightness_pct" not in calls[-1][2]


@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_stable_low_lux_not_a_cloud_drop(hass, automations_yaml, input_boolean_service_calls, freezer):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    await start_session(hass, freezer, calls, baseline=11)
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 181)
    assert len(calls) == 1
    hass.states.async_set(LUX, "7")
    await drain()
    await tick(hass, freezer, 181)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 2
    assert calls[-1][2]["brightness_pct"] == 100


@pytest.mark.parametrize("manual", ["on", "off"])
@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_manual_member_intent_cancels_cloud(hass, automations_yaml, input_boolean_service_calls, freezer, manual):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    await start_session(hass, freezer, calls)
    data = {"entity_id": "light.desk_light"}
    if manual == "on":
        data["brightness_pct"] = 85  # same-value explicit manual instruction
    await hass.services.async_call("light", "turn_" + manual, data, context=Context(user_id="manual"), blocking=True)
    await drain()
    assert hass.states.get(SESSION).attributes["current"] == 0
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 181)
    assert len(calls) == 2
    assert hass.states.is_state("light.desk_light", manual)


@pytest.mark.freeze_time("2026-05-05 16:29:00-07:00")
async def test_1630_cannot_cancel_unoccupied_door_cleanup(hass, automations_yaml, input_boolean_service_calls, freezer):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls, occupied=False)
    hass.states.async_set(DOOR, "on")
    await drain()
    assert len(calls) == 1 and calls[0][0] == "turn_on"
    assert hass.states.get(MANAGER).attributes["current"] == 1
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 10)
    hass.states.async_set(LUX, "20")
    await drain()
    await tick(hass, freezer, 50)
    assert hass.states.get(MANAGER).attributes["current"] == 1
    assert len(calls) == 1
    await tick(hass, freezer, 119)
    await tick(hass, freezer, 0.2)
    assert [call[0] for call in calls] == ["turn_on", "turn_off"]
    assert all(hass.states.is_state(m, "off") for m in MEMBERS)


@pytest.mark.parametrize("after_cloud", [False, True])
@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_transient_membership_invalidates_entire_session(
    hass, automations_yaml, input_boolean_service_calls, freezer, after_cloud
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    await start_session(hass, freezer, calls)
    hass.states.async_set(LUX, "10")
    await drain()
    if after_cloud:
        await tick(hass, freezer, 181)
        await tick(hass, freezer, 0.2)
        assert len(calls) == 2
        await tick(hass, freezer, 10.1)
    else:
        await tick(hass, freezer, 1)
        assert len(calls) == 1

    # A group-only transient does not change individual member epochs. Even
    # if it recovers before dispatch, it cannot skip the full lux debounce
    # or cause an early scheduled color temperature change.
    hass.states.async_set(GROUP, "on", {"entity_id": MEMBERS[:-1]})
    await drain()
    hass.states.async_set(GROUP, "on", {"entity_id": MEMBERS})
    await drain()
    await tick(hass, freezer, 0.3)
    assert len(calls) == (2 if after_cloud else 1)
    await tick(hass, freezer, 181)
    assert len(calls) == (2 if after_cloud else 1)
    assert all(hass.states.get(m).attributes["color_temp_kelvin"] == 4000 for m in MEMBERS)


@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_no_fresh_post_on_lux_report_cannot_arm_cloud_detection(
    hass, automations_yaml, input_boolean_service_calls, freezer
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    hass.states.async_set(MOTION, "on")
    await drain()
    assert len(calls) == 1
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 30.1)
    await tick(hass, freezer, 30.1)
    # The pre-ON sample is still cached; there was no valid fresh baseline.
    hass.states.async_set(LUX, "1")
    await drain()
    await tick(hass, freezer, 181)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 1


@pytest.mark.freeze_time("2026-05-05 16:29:50-07:00")
async def test_schedule_catches_up_after_owned_room_settles(
    hass, automations_yaml, input_boolean_service_calls, freezer
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    hass.states.async_set(MOTION, "on")
    await drain()
    assert len(calls) == 1 and calls[0][2]["brightness_pct"] == 85
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 10)
    hass.states.async_set(LUX, "20")
    await drain()
    await tick(hass, freezer, 20.1)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 2
    assert sorted(calls[-1][1]) == sorted(MEMBERS)
    assert calls[-1][2]["brightness_pct"] == 100
    assert calls[-1][2]["color_temp_kelvin"] == 3700


@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_door_session_waits_for_occupancy_then_arms_after_manager_idle(
    hass, automations_yaml, input_boolean_service_calls, freezer
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls, occupied=False)
    hass.states.async_set(DOOR, "on")
    await drain()
    assert len(calls) == 1 and hass.states.get(MANAGER).attributes["current"] == 1
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 10)
    hass.states.async_set(LUX, "20")
    await drain()
    await tick(hass, freezer, 30)
    # Door-only lighting is not a valid brightness session yet.
    assert len(calls) == 1
    assert hass.states.get(SESSION).attributes["current"] == 1
    hass.states.async_set(ROOM, "on")
    hass.states.async_set(MOTION, "on")
    await drain()
    assert hass.states.get(MANAGER).attributes["current"] == 0
    hass.states.async_set(MOTION, "off")
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 179)
    assert len(calls) == 1
    await tick(hass, freezer, 1.1)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 2 and calls[-1][2]["brightness_pct"] == 100



async def settled_lux(hass, freezer, baseline=20):
    await tick(hass, freezer, 2)
    await tick(hass, freezer, 10)
    hass.states.async_set(LUX, str(baseline))
    await drain()
    await tick(hass, freezer, 20.1)


@pytest.mark.freeze_time("2026-05-05 16:28:30-07:00")
async def test_pending_homekit_off_cancels_genuine_owned_schedule(
    hass, automations_yaml, input_boolean_service_calls, freezer,
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    await start_session(hass, freezer, calls)
    deadline = dt_util.now().replace(hour=16, minute=30, second=0, microsecond=0)
    await tick(hass, freezer, (deadline - dt_util.now()).total_seconds() - 0.2)
    intent = Context()
    hass.bus.async_fire("homekit_state_change", {
        "entity_id": GROUP, "service": "turn_off", "value": "Set state to False",
    }, context=intent)
    await drain()
    assert hass.states.get(F09).attributes["current"] == 1
    assert hass.states.get(SESSION).attributes["current"] == 0
    # Actual delayed Matter feedback arrives after the scheduled time.
    await tick(hass, freezer, 0.4)
    assert len(calls) == 1
    for member in MEMBERS:
        hass.states.async_set(member, "off", context=intent)
    hass.states.async_set(GROUP, "off", {"entity_id": MEMBERS}, context=intent)
    await drain()
    await tick(hass, freezer, 0.2)
    assert hass.states.is_state(AUTO, "off")
    assert len(calls) == 1


@pytest.mark.freeze_time("2026-05-05 16:28:30-07:00")
async def test_ordinary_genuine_owned_schedule(
    hass, automations_yaml, input_boolean_service_calls, freezer,
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    await start_session(hass, freezer, calls)
    deadline = dt_util.now().replace(hour=16, minute=30, second=0, microsecond=0)
    await tick(hass, freezer, (deadline - dt_util.now()).total_seconds() + 0.1)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 2
    assert sorted(calls[-1][1]) == sorted(MEMBERS)
    assert calls[-1][2]["brightness_pct"] == 100
    assert calls[-1][2]["color_temp_kelvin"] == 3700


@pytest.mark.parametrize("producer", ["hold", "wake"])
@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_trusted_automatic_hold_and_final_wake_establish_session(
    hass, automations_yaml, input_boolean_service_calls, freezer, producer,
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls, producer=producer)
    if producer == "hold":
        hass.bus.async_fire("timer.finished", {"entity_id": "timer.bedroom_occupancy_hold"})
        await drain()
    else:
        await hass.services.async_call("input_boolean", "turn_off", {"entity_id": SLEEP}, blocking=True)
        await drain()
        await tick(hass, freezer, 0.6)
        for _ in range(9):
            await tick(hass, freezer, 1.1)
    assert hass.states.is_state(AUTO, "on")
    assert hass.states.is_state("input_boolean.bedroom_sleep_override_active", "off")
    initial = [c for c in calls if c[0] == "turn_on" and c[2].get("brightness_pct") == 85]
    # No duplicate adaptive manager command on the trusted initial feedback.
    assert len(initial) == 1
    assert hass.states.get(SESSION).attributes["current"] == 1
    hass.states.async_set(MOTION, "off")
    await settled_lux(hass, freezer)
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 181)
    await tick(hass, freezer, 0.2)
    boosts = [c for c in calls if c[0] == "turn_on" and c[2].get("brightness_pct") == 100]
    assert len(boosts) == 1
    assert sorted(boosts[0][1]) == sorted(MEMBERS)


@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_manual_intent_during_delayed_source_cannot_adopt_matching_feedback(
    hass, automations_yaml, input_boolean_service_calls, freezer,
):
    blocked = {"started": asyncio.Event(), "release": asyncio.Event()}
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls, block_initial=blocked)
    hass.states.async_set(MOTION, "on")
    await drain()
    assert blocked["started"].is_set()
    # Same-value user intent while the auto command is blocked; subsequent
    # anonymous Matter reports matching the old settings cannot adopt it.
    await hass.services.async_call("light", "turn_on", {
        "entity_id": "light.desk_light", "brightness_pct": 85, "color_temp_kelvin": 4000,
    }, blocking=True, context=Context(user_id="manual"))
    blocked["release"].set()
    await drain()
    for member in MEMBERS:
        hass.states.async_set(member, "on", {
            "brightness": 217, "color_temp_kelvin": 4000, "color_mode": "color_temp",
        }, context=Context())
    hass.states.async_set(GROUP, "on", {"entity_id": MEMBERS}, context=Context())
    await drain()
    await tick(hass, freezer, 4)
    await settled_lux(hass, freezer)
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 181)
    await tick(hass, freezer, 0.2)
    assert not [c for c in calls if c[0] == "turn_on" and c[2].get("brightness_pct") == 100]


@pytest.mark.freeze_time("2026-05-05 14:00:00-07:00")
async def test_source_guard_aborts_after_request_and_stale_state_cannot_rearm(
    hass, automations_yaml, input_boolean_service_calls, freezer,
):
    from homeassistant.core import callback

    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)

    @callback
    def disable_auto_on_after_session_request(_event):
        # Change the user preference after the announcement but before the
        # physical initial command. The old final guard must still apply.
        hass.states.async_set(AUTO, "off")

    remove = hass.bus.async_listen(
        "bedroom_auto_brightness_session_started", disable_auto_on_after_session_request,
    )
    hass.states.async_set(MOTION, "on")
    await drain()
    remove()
    assert calls == []
    assert hass.states.is_state(AUTO, "off")
    await tick(hass, freezer, 0.5)
    hass.states.async_set(AUTO, "on")
    for member in MEMBERS:
        hass.states.async_set(member, "on", {
            "brightness": 217, "color_temp_kelvin": 4000, "color_mode": "color_temp",
        }, context=Context())
    hass.states.async_set(GROUP, "on", {"entity_id": MEMBERS}, context=Context())
    await drain()
    await tick(hass, freezer, 5)
    await settled_lux(hass, freezer)
    hass.states.async_set(LUX, "10")
    await drain()
    await tick(hass, freezer, 181)
    await tick(hass, freezer, 0.2)
    assert not [c for c in calls if c[0] == "turn_on" and c[2].get("brightness_pct") == 100]


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_early_morning_session_owns_same_day_1630(
    hass, automations_yaml, input_boolean_service_calls, freezer,
):
    """A healthy overnight session must not lose the same day's schedule at 12h."""
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    hass.states.async_set(MOTION, "on")
    await drain()
    assert len(calls) == 1 and calls[0][2]["brightness_pct"] == 5
    await settled_lux(hass, freezer)
    hass.states.async_set(MOTION, "off")
    await drain()
    # Previously the controller expired at 15:30:32.1 despite healthy ownership.
    await tick(hass, freezer, 12 * 3600 + 1)
    assert hass.states.get(SESSION).attributes["current"] == 1
    assert len(calls) == 1
    deadline = dt_util.now().replace(hour=16, minute=30, second=0, microsecond=0)
    await tick(hass, freezer, (deadline - dt_util.now()).total_seconds() + 0.1)
    await tick(hass, freezer, 0.2)
    assert len(calls) == 2
    assert sorted(calls[-1][1]) == sorted(MEMBERS)
    assert calls[-1][2]["brightness_pct"] == 100
    assert calls[-1][2]["color_temp_kelvin"] == 3700


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_missed_schedule_must_not_boost_on_later_calendar_day(
    hass, automations_yaml, input_boolean_service_calls, freezer,
):
    calls = await setup_room(hass, automations_yaml, input_boolean_service_calls)
    hass.states.async_set(MOTION, "on")
    await drain()
    await settled_lux(hass, freezer)
    hass.states.async_set(MOTION, "off")
    await drain()
    assert len(calls) == 1 and hass.states.get(SESSION).attributes["current"] == 1
    # Model a clock jump or system suspension beyond the original calendar day.
    tomorrow = dt_util.now().replace(hour=8, minute=0, second=0, microsecond=0) + timedelta(days=1)
    await tick(hass, freezer, (tomorrow - dt_util.now()).total_seconds())
    await tick(hass, freezer, 0.2)
    assert len(calls) == 1
    assert hass.states.get(SESSION).attributes["current"] == 0
