from __future__ import annotations

from datetime import timedelta
from typing import Any
import pytest
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

# Matter reports the applied values asynchronously and not always with the
# service call context. The baseline fixture's empty attrs are insufficient
# evidence of a successful physical dim-light command.
NIGHT_ATTRS = {"brightness": 8, "color_temp_kelvin": 2200, "color_mode": "color_temp"}


@pytest.fixture
def light_service_calls(hass, light_service_calls):
    async def on(call):
        light_service_calls.append(call)
        hass.states.async_set("light.window_light", "on", NIGHT_ATTRS, context=call.context)
    hass.services.async_register("light", "turn_on", on)
    return light_service_calls



def test_late_night_dim_light_config_brightness_and_transitions(
    late_night_dim_light_config: dict[str, Any],
) -> None:
    """Verify the night light uses 3%, 2200K, and three-second fades."""
    actions = late_night_dim_light_config["automation"][0]["actions"]
    repeat_seq = next(action["repeat"]["sequence"] for action in actions if "repeat" in action)
    turn_on_action = repeat_seq[0]
    assert turn_on_action["action"] == "light.turn_on"
    assert turn_on_action["data"]["brightness_pct"] == 3
    assert turn_on_action["data"]["color_temp_kelvin"] == 2200
    assert turn_on_action["data"]["transition"] == 3
    assert turn_on_action["target"]["entity_id"] == "light.window_light"

    turn_off_action = next(action for action in repeat_seq if action.get("action") == "light.turn_off")
    assert turn_off_action["data"]["transition"] == 3
    assert turn_off_action["target"]["entity_id"] == "light.window_light"


async def test_late_night_dim_light_executes_service_call(
    hass,
    late_night_dim_light_config,
    light_service_calls,
    input_boolean_service_calls,
) -> None:
    """On motion during sleep, turn on the window light at 3% and 2200K with a three-second fade."""

    hass.states.async_set("input_boolean.bedroom_night_light_manual_hold", "off")
    hass.states.async_set("light.window_light", "off")
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "on")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    await hass.async_block_till_done()

    # Trigger motion during sleep: repeat while loop enters because occupancy is on
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "on")
    import asyncio
    await asyncio.sleep(0)

    # Now set occupancy off so wait_for_trigger and while loop terminate cleanly
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=5))
    await hass.async_block_till_done()

    turn_on_calls = [
        c
        for c in light_service_calls
        if c.domain == "light"
        and c.service == "turn_on"
        and "light.window_light" in c.data.get("entity_id", [])
    ]
    assert len(turn_on_calls) >= 1
    assert turn_on_calls[0].data.get("brightness_pct") == 3
    assert turn_on_calls[0].data.get("color_temp_kelvin") == 2200
    assert turn_on_calls[0].data.get("transition") == 3


async def test_late_night_dim_light_blocked_when_sleeping_mode_off(
    hass,
    late_night_dim_light_config,
    light_service_calls,
    input_boolean_service_calls,
) -> None:
    """Do not trigger late-night dim light mode when sleeping mode is off."""

    hass.states.async_set("input_boolean.bedroom_night_light_manual_hold", "off")
    hass.states.async_set("light.window_light", "off")
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "off")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    await hass.async_block_till_done()

    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "on")
    await hass.async_block_till_done()

    turn_on_calls = [
        c
        for c in light_service_calls
        if c.domain == "light"
        and c.service == "turn_on"
        and "light.window_light" in c.data.get("entity_id", [])
    ]
    assert len(turn_on_calls) == 0


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("control,value,restore", [("input_boolean.automations_enabled", "off", None), ("input_boolean.automations_enabled", "off", "on"), ("input_boolean.sleeping_mode", "off", None), ("input_boolean.focus_mode", "on", None)])
async def test_night_light_control_change_stops_old_run(hass, late_night_dim_light_config, light_service_calls, control, value, restore, freezer, input_boolean_service_calls):
    import asyncio
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    for entity, state in {"input_boolean.automations_enabled": "on", "input_boolean.sleeping_mode": "on", "input_boolean.focus_mode": "off", "light.bedroom_lights": "off", "light.window_light": "off", "input_boolean.bedroom_night_light_manual_hold": "off", motion: "off"}.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    started = asyncio.Event()
    async def light_on(call):
        light_service_calls.append(call)
        hass.states.async_set("light.window_light", "on", NIGHT_ATTRS, context=call.context)
        started.set()
    hass.services.async_register("light", "turn_on", light_on)
    hass.states.async_set(motion, "on")
    await asyncio.wait_for(started.wait(), timeout=2)
    # Drain immediate callbacks without waiting for the long running script itself.
    for _ in range(20):
        await asyncio.sleep(0)
    freezer.move_to(dt_util.utcnow() + timedelta(milliseconds=10))
    hass.states.async_set(control, value)
    if restore:
        freezer.move_to(dt_util.utcnow() + timedelta(milliseconds=10))
        hass.states.async_set(control, restore)
    hass.states.async_set(motion, "off")
    for _ in range(20):
        await asyncio.sleep(0)
    now = dt_util.utcnow() + timedelta(seconds=6)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    for _ in range(20):
        await asyncio.sleep(0)
    now += timedelta(seconds=60)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    for _ in range(20):
        await asyncio.sleep(0)
    actual = [c.service for c in light_service_calls]
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()
    assert actual == ["turn_on"]



@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_motion_already_off_after_initial_window_light_service(
    hass, late_night_dim_light_config, light_service_calls, freezer, input_boolean_service_calls
):
    import asyncio
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    for entity, state in {
        "input_boolean.automations_enabled": "on", "input_boolean.sleeping_mode": "on",
        "input_boolean.focus_mode": "off", "light.bedroom_lights": "off",
        "light.window_light": "off", "input_boolean.bedroom_night_light_manual_hold": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    started = asyncio.Event()

    async def light_on(call):
        light_service_calls.append(call)
        hass.states.async_set("light.window_light", "on", NIGHT_ATTRS, context=call.context)
        hass.states.async_set(motion, "off")
        started.set()
        await asyncio.sleep(0)

    hass.services.async_register("light", "turn_on", light_on)
    hass.states.async_set(motion, "on")
    await asyncio.wait_for(started.wait(), timeout=2)
    for _ in range(30):
        await asyncio.sleep(0)
    t0 = dt_util.utcnow()
    freezer.move_to(t0 + timedelta(seconds=1))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(20):
        await asyncio.sleep(0)
    at_one_second = [c.service for c in light_service_calls]
    freezer.move_to(t0 + timedelta(seconds=3))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(20):
        await asyncio.sleep(0)
    freezer.move_to(t0 + timedelta(seconds=3.2))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(20):
        await asyncio.sleep(0)
    at_three_seconds = [c.service for c in light_service_calls]
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()
    assert at_one_second == ["turn_on"]
    assert at_three_seconds == ["turn_on", "turn_off"]


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("manual_state,manual_attrs", [("off", {}), ("on", {"brightness": 200})])
async def test_night_light_manual_takeover_until_new_sleep(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls,
    freezer, manual_state, manual_attrs,
):
    import asyncio
    from homeassistant.core import Context

    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    sleep = "input_boolean.sleeping_mode"
    hold = "input_boolean.bedroom_night_light_manual_hold"
    window = "light.window_light"
    for entity, state in {
        "input_boolean.automations_enabled": "on", sleep: "on",
        "input_boolean.focus_mode": "off", hold: "off", "light.bedroom_lights": "off",
        window: "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    started = asyncio.Event()

    async def on(call):
        light_service_calls.append(call)
        hass.states.async_set(window, "on", NIGHT_ATTRS, context=call.context)
        started.set()

    async def drain():
        for _ in range(40):
            await asyncio.sleep(0)

    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    hass.services.async_register("light", "turn_on", on)
    hass.states.async_set(motion, "on")
    await asyncio.wait_for(started.wait(), timeout=2)
    await drain()
    hass.states.async_set(window, manual_state, manual_attrs, context=Context(user_id="manual-user"))
    await drain()
    hass.states.async_set(motion, "off")
    await tick(3)
    await tick(60)
    assert hass.states.is_state(hold, "on")
    assert hass.states.is_state(window, manual_state)
    assert [call.service for call in light_service_calls] == ["turn_on"]

    # Even if the light is manually off, later activity cannot restart the session.
    hass.states.async_set(window, "off", context=Context(user_id="manual-user"))
    hass.states.async_set(motion, "on")
    await tick(60)
    assert [call.service for call in light_service_calls] == ["turn_on"]

    # Unknown -> on is NOT a trustworthy fresh Sleep session.
    hass.states.async_set(sleep, "unknown")
    await drain()
    hass.states.async_set(sleep, "on")
    await drain()
    hass.bus.async_fire("automation_reloaded")
    await drain()
    assert hass.states.is_state(hold, "on")
    hass.states.async_set(motion, "off")
    await drain()
    hass.states.async_set(motion, "on")
    await tick(60)
    assert [call.service for call in light_service_calls] == ["turn_on"]

    hass.states.async_set(sleep, "off")
    await drain()
    hass.states.async_set(sleep, "on")
    await drain()
    assert hass.states.is_state(hold, "off")
    hass.states.async_set(motion, "off")
    await drain()
    hass.states.async_set(motion, "on")
    await drain()
    assert [call.service for call in light_service_calls] == ["turn_on", "turn_on"]
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.parametrize("restored", ["on", "off"])
async def test_manual_hold_restores_and_actual_reload_preserves_it(
    hass, configuration_yaml, late_night_dim_light_config, light_service_calls,
    restored,
):
    from copy import deepcopy
    from unittest.mock import patch
    import asyncio
    from homeassistant.core import State
    from pytest_homeassistant_custom_component.common import mock_restore_cache

    key = "bedroom_night_light_manual_hold"
    hold = "input_boolean." + key
    sleep = "input_boolean.sleeping_mode"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    mock_restore_cache(hass, [State(hold, restored)])
    assert "initial" not in configuration_yaml["input_boolean"][key]
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": {
        key: configuration_yaml["input_boolean"][key],
    }})
    assert hass.states.is_state(hold, restored)

    for entity, state in {
        sleep: "on", motion: "off", "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off", "light.window_light": "on",
        "light.bedroom_lights": "on",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    replacement = deepcopy(late_night_dim_light_config)
    for row in replacement["automation"]:
        row["description"] = "Replacement after actual reload"
    with patch("homeassistant.config.async_hass_config_yaml", return_value=replacement):
        await hass.services.async_call("automation", "reload", blocking=True)
    hass.states.async_set(motion, "on")
    for _ in range(40):
        await asyncio.sleep(0)
    assert hass.states.is_state(hold, restored)
    # Already lit at replacement; ownership is unproved, so do not clean it up.
    assert not light_service_calls
    # Fresh motion after the light is off still cannot override a restored hold.
    # The known-unheld control is allowed to resume normal motion lighting.
    hass.states.async_set("light.window_light", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set(motion, "off")
    for _ in range(40):
        await asyncio.sleep(0)
    hass.states.async_set(motion, "on")
    for _ in range(40):
        await asyncio.sleep(0)
    assert [call.service for call in light_service_calls] == (["turn_on"] if restored == "off" else [])
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("scenario", ["unattributed", "unavailable", "manual_service"])
async def test_ambiguous_or_direct_service_takeover_does_not_send_off(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls,
    freezer, scenario,
):
    import asyncio
    from homeassistant.core import Context

    hold = "input_boolean.bedroom_night_light_manual_hold"
    window = "light.window_light"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    for entity, state in {
        "input_boolean.sleeping_mode": "on", hold: "off",
        "input_boolean.automations_enabled": "on", "input_boolean.focus_mode": "off",
        window: "off", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    started = asyncio.Event()

    async def on(call):
        light_service_calls.append(call)
        if scenario == "unattributed":
            hass.states.async_set(window, "on", context=Context())
        elif scenario == "unavailable":
            hass.states.async_set(window, "unavailable", context=call.context)
        else:
            hass.states.async_set(window, "on", NIGHT_ATTRS, context=call.context)
        started.set()

    hass.services.async_register("light", "turn_on", on)
    hass.states.async_set(motion, "on")
    await asyncio.wait_for(started.wait(), timeout=2)
    for _ in range(40):
        await asyncio.sleep(0)
    if scenario == "manual_service":
        # Direct UI service intent is sufficient even if the group/device hasn't reported.
        hass.bus.async_fire("call_service", {
            "domain": "light", "service": "turn_on",
            "service_data": {"entity_id": ["light.bedroom_lights"], "brightness": 200},
        }, context=Context(user_id="manual-user"))
    for _ in range(40):
        await asyncio.sleep(0)
    hass.states.async_set(motion, "off")
    freezer.tick(timedelta(seconds=3))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(40):
        await asyncio.sleep(0)
    freezer.tick(timedelta(seconds=3))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(40):
        await asyncio.sleep(0)
    assert hass.states.is_state(hold, "on")
    assert [call.service for call in light_service_calls] == ["turn_on"]
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_owned_night_light_normal_repeat_does_not_latch_manual_hold(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls, freezer,
):
    import asyncio

    hold = "input_boolean.bedroom_night_light_manual_hold"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    for entity, state in {
        "input_boolean.sleeping_mode": "on", hold: "off",
        "input_boolean.automations_enabled": "on", "input_boolean.focus_mode": "off",
        window: "off", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()

    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        for _ in range(50):
            await asyncio.sleep(0)

    hass.states.async_set(motion, "on")
    await tick(0)
    assert [c.service for c in light_service_calls] == ["turn_on"]
    await tick(3)
    await tick(48)
    await tick(0.2)
    assert [c.service for c in light_service_calls] == ["turn_on", "turn_off"]
    assert hass.states.is_state(hold, "off")
    await tick(5)
    assert [c.service for c in light_service_calls] == ["turn_on", "turn_off", "turn_on"]
    assert hass.states.is_state(hold, "off")
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()


async def test_manual_intent_is_recorded_during_master_pause(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls,
):
    """Explicit manual preference remains meaningful while device automations are paused."""
    import asyncio
    from homeassistant.core import Context

    hold = "input_boolean.bedroom_night_light_manual_hold"
    sleep = "input_boolean.sleeping_mode"
    master = "input_boolean.automations_enabled"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    for entity, state in {
        sleep: "on", master: "off", hold: "off", "input_boolean.focus_mode": "off",
        window: "on", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    hass.states.async_set(window, "off", context=Context(user_id="manual-user"))
    await hass.async_block_till_done()
    assert hass.states.is_state(hold, "on")
    hass.states.async_set(master, "on")
    hass.states.async_set(motion, "on")
    await hass.async_block_till_done()
    assert not light_service_calls

    # A genuinely new Sleep session while paused resets intent but cannot control a light.
    hass.states.async_set(master, "off")
    hass.states.async_set(sleep, "off")
    await hass.async_block_till_done()
    hass.states.async_set(sleep, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(hold, "off")
    assert not light_service_calls

@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("feedback", ["delayed_anonymous", "anonymous_after_fade", "wrong_level", "wrong_color", "manual_on", "manual_service_during_fade", "anonymous_off_during_steady", "wrong_level_during_steady", "competing_service", "unavailable_during_steady"])
async def test_matter_feedback_and_manual_intent(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls, freezer, feedback,
):
    import asyncio
    from homeassistant.core import Context

    hold = "input_boolean.bedroom_night_light_manual_hold"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    for entity, state in {
        "input_boolean.sleeping_mode": "on", hold: "off", "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off", window: "off", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    started = asyncio.Event()
    async def on(call):
        # Actual trace: success returns before the light reports its new state.
        light_service_calls.append(call)
        started.set()
    async def drain():
        for _ in range(50):
            await asyncio.sleep(0)
    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    hass.services.async_register("light", "turn_on", on)
    hass.states.async_set(motion, "on")
    await asyncio.wait_for(started.wait(), timeout=2)
    await drain()
    assert hass.states.is_state(hold, "off")
    # Intermediate and final Matter reports have new, unattributed contexts.
    hass.states.async_set(window, "on", {**NIGHT_ATTRS, "brightness": 3}, context=Context())
    await tick(1)
    assert hass.states.is_state(hold, "off")
    if feedback == "manual_service_during_fade":
        hass.bus.async_fire("call_service", {"domain": "light", "service": "turn_on", "service_data": {"entity_id": [window]}}, context=Context(user_id="manual"))
    if feedback == "manual_on":
        hass.states.async_set(window, "on", {**NIGHT_ATTRS, "brightness": 8}, context=Context(user_id="manual"))
    elif feedback != "anonymous_after_fade":
        attrs = {**NIGHT_ATTRS, "brightness": 7, "color_temp_kelvin": 2202}
        if feedback == "wrong_level":
            attrs["brightness"] = 200
        if feedback == "wrong_color":
            attrs["color_temp_kelvin"] = 4000
        hass.states.async_set(window, "on", attrs, context=Context())
    await tick(2)
    if feedback == "anonymous_after_fade":
        assert hass.states.is_state(hold, "off")
        hass.states.async_set(window, "on", NIGHT_ATTRS, context=Context())
        await tick(0.5)
    # Changes in unrelated status attributes should not cancel night light.
    if feedback in ("delayed_anonymous", "anonymous_after_fade"):
        hass.states.async_set(window, "on", {**NIGHT_ATTRS, "friendly_name": "Window updated"}, context=Context())
        await tick(0)
    if feedback == "anonymous_off_during_steady":
        hass.states.async_set(window, "off", context=Context())
    if feedback == "wrong_level_during_steady":
        hass.states.async_set(window, "on", {**NIGHT_ATTRS, "brightness": 40}, context=Context())
    if feedback == "unavailable_during_steady":
        hass.states.async_set(window, "unavailable", context=Context())
    if feedback == "competing_service":
        hass.bus.async_fire("call_service", {"domain": "light", "service": "turn_on", "service_data": {"entity_id": ["light.bedroom_lights"]}}, context=Context())
    await tick(3)
    hass.states.async_set(motion, "off")
    await drain()
    await tick(3)
    await tick(0.2)
    actual = [c.service for c in light_service_calls]
    if feedback in ("delayed_anonymous", "anonymous_after_fade"):
        assert actual == ["turn_on", "turn_off"]
        assert hass.states.is_state(hold, "off")
    else:
        assert actual == ["turn_on"]
        assert hass.states.is_state(hold, "on")
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()

@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("feedback", ["delayed_off", "direct_manual_command", "never_off"])
async def test_matter_off_fade_and_no_unwanted_revival(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls, freezer, feedback,
):
    import asyncio
    from homeassistant.core import Context

    hold = "input_boolean.bedroom_night_light_manual_hold"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    for entity, state in {
        "input_boolean.sleeping_mode": "on", hold: "off", "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off", window: "off", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    async def drain():
        for _ in range(50):
            await asyncio.sleep(0)
    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    async def off(call):
        light_service_calls.append(call)
        # A successful service returns before the Matter device reports off.
    hass.services.async_register("light", "turn_off", off)
    hass.states.async_set(motion, "on")
    await tick(0)
    await tick(3)
    await tick(48)
    await tick(0.2)
    assert [c.service for c in light_service_calls] == ["turn_on", "turn_off"]
    hass.states.async_set(window, "on", {**NIGHT_ATTRS, "brightness": 4}, context=Context())
    await tick(1)
    assert hass.states.is_state(hold, "off")
    if feedback == "direct_manual_command":
        hass.bus.async_fire("call_service", {"domain": "light", "service": "turn_on", "service_data": {"entity_id": [window]}}, context=Context(user_id="manual"))
        hass.states.async_set(window, "on", {"brightness": 200}, context=Context(user_id="manual"))
    elif feedback == "delayed_off":
        hass.states.async_set(window, "off", context=Context())
    await tick(3.1)
    if feedback == "never_off":
        await tick(1.1)
    if feedback == "delayed_off":
        assert [c.service for c in light_service_calls] == ["turn_on", "turn_off", "turn_on"]
        assert hass.states.is_state(hold, "off")
    else:
        assert [c.service for c in light_service_calls] == ["turn_on", "turn_off"]
        assert hass.states.is_state(hold, "on")
    await hass.services.async_call("automation", "turn_off", {"entity_id": "automation.bedroom_late_night_dim_light_mode"}, blocking=True)
    await hass.async_block_till_done()

@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("selector", [
    "entity", "known_group", "other_group", "all", "device", "area", "floor",
    "entity_label", "device_label", "area_label", "parent_context",
    "unrelated_entity", "unrelated_area", "unrelated_label", "no_target",
    "empty_target", "none_target",
])
async def test_manual_target_selectors_during_final_decision(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls, freezer, selector,
):
    import asyncio
    from homeassistant.core import Context
    from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
    from homeassistant.helpers import floor_registry as fr, label_registry as lr
    from pytest_homeassistant_custom_component.common import MockConfigEntry

    hold = "input_boolean.bedroom_night_light_manual_hold"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    automation_id = "automation.bedroom_late_night_dim_light_mode"

    labels_reg = lr.async_get(hass)
    el = labels_reg.async_create("Window label").label_id
    dl = labels_reg.async_create("Device label").label_id
    al = labels_reg.async_create("Area label").label_id
    ul = labels_reg.async_create("Unrelated label").label_id
    floor = fr.async_get(hass).async_create("Upper").floor_id
    area = ar.async_get(hass).async_create("Bedroom", floor_id=floor, labels={al}).id
    other_area = ar.async_get(hass).async_create("Other").id
    entry = MockConfigEntry(domain="matter")
    entry.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={("matter", "window")}, name="Window",
    )
    dr.async_get(hass).async_update_device(device.id, area_id=area, labels={dl})
    registry = er.async_get(hass)
    registered = registry.async_get_or_create(
        "light", "matter", "window", config_entry=entry, device_id=device.id,
        suggested_object_id="window_light",
    )
    assert registered.entity_id == window
    registry.async_update_entity(window, labels={el})

    for entity, state in {
        "input_boolean.sleeping_mode": "on", hold: "off", "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off", window: "off", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    hass.states.async_set("group.window_test", "off", {"entity_id": [window]})
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    async def drain():
        for _ in range(50):
            await asyncio.sleep(0)
    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()
    hass.states.async_set(motion, "on")
    await tick(0)
    await tick(3)
    hass.states.async_set(motion, "off")
    await drain()
    await tick(2.1)
    # Final 150ms intent drain has begun, before the shutdown is issued.
    assert [c.service for c in light_service_calls] == ["turn_on"]
    assert hass.states.is_state(hold, "off")

    # Simulate a real service invocation with a target, but intentionally delay
    # all hardware feedback. The observer must act on intent, not state.
    async def manual_on(call):
        pass
    hass.services.async_register("light", "turn_on", manual_on)
    targets = {
        "entity": {"entity_id": window},
        "known_group": {"entity_id": ["light.bedroom_lights"]},
        "other_group": {"entity_id": ["group.window_test"]},
        "all": {"entity_id": "all"},
        "device": {"device_id": [device.id]},
        "area": {"area_id": area},
        "floor": {"floor_id": [floor]},
        "entity_label": {"label_id": el},
        "device_label": {"label_id": [dl]},
        "area_label": {"label_id": [al]},
        "parent_context": {"entity_id": window},
        "unrelated_entity": {"entity_id": ["light.other"]},
        "unrelated_area": {"area_id": [other_area]},
        "unrelated_label": {"label_id": ul},
        "no_target": {},
        "empty_target": {"entity_id": []},
        "none_target": {"entity_id": None},
    }
    ctx = (Context(parent_id=hass.states.get(automation_id).context.id)
           if selector == "parent_context" else Context(user_id="manual"))
    await hass.services.async_call("light", "turn_on", {}, target=targets[selector], context=ctx, blocking=True)
    await drain()
    await tick(0.2)
    positive = selector not in {"unrelated_entity", "unrelated_area", "unrelated_label", "no_target", "empty_target", "none_target"}
    assert hass.states.is_state(hold, "on" if positive else "off")
    assert [c.service for c in light_service_calls] == (["turn_on"] if positive else ["turn_on", "turn_off"])
    await hass.services.async_call("automation", "turn_off", {"entity_id": automation_id}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.parametrize(
    ("other_when", "context_kind"),
    [
        (when, kind)
        for when in ("mid_cycle", "between_cycles", "before_first_motion")
        for kind in ("direct_user", "anonymous_native", "other_automation")
    ] + [
        ("stale_group_off", "anonymous_native"),
        ("group_unknown", "anonymous_native"),
        ("recovered_before_repeat", "direct_user"),
        ("unavailable_member", "anonymous_native"),
    ],
)
@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_night_light_repeat_requires_room_dark(
    hass, late_night_dim_light_config, input_boolean_service_calls, freezer,
    other_when, context_kind,
):
    """Apply the original room-dark eligibility to each new Window cycle."""
    import asyncio
    from homeassistant.core import Context

    hold = "input_boolean.bedroom_night_light_manual_hold"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    desk = "light.desk_light"
    group = "light.bedroom_lights"
    members = [window, desk, "light.tv_light", "light.bed_light"]
    automation = "automation.bedroom_late_night_dim_light_mode"
    for entity, value in {
        "input_boolean.automations_enabled": "on",
        "input_boolean.sleeping_mode": "on", "input_boolean.focus_mode": "off",
        hold: "off", motion: "off", **{member: "off" for member in members},
    }.items():
        hass.states.async_set(entity, value)
    if other_when == "unavailable_member":
        hass.states.async_set(desk, "unavailable")

    # Use a registered native HA Light Group source, not just a synthetic
    # group-shaped state. Template expand() recognizes native group sources.
    from homeassistant.helpers.template import expand
    assert await async_setup_component(hass, "light", {"light": [{
        "platform": "group", "name": "Bedroom Lights", "entities": members,
    }]})
    await hass.async_block_till_done()
    assert {item.entity_id for item in expand(hass, group)} == set(members)

    def report_group(context=None):
        # Default light-group "any" semantics: known ON if any member is ON;
        # otherwise known OFF if another member is known OFF.
        state = "on" if any(hass.states.is_state(m, "on") for m in members) else "off"
        hass.states.async_set(group, state, {"entity_id": members}, context=context)

    report_group()
    calls = []

    async def set_members(call, state):
        targets = call.data["entity_id"]
        targets = [targets] if isinstance(targets, str) else targets
        for entity in targets:
            calls.append((state, entity))
            attrs = NIGHT_ATTRS if state == "on" and entity == window else (
                {"brightness": 120} if state == "on" else {}
            )
            hass.states.async_set(entity, state, attrs, context=call.context)
        report_group(call.context)

    async def on(call):
        await set_members(call, "on")

    async def off(call):
        await set_members(call, "off")

    hass.services.async_register("light", "turn_on", on)
    hass.services.async_register("light", "turn_off", off)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()

    async def drain():
        for _ in range(50):
            await asyncio.sleep(0)

    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    async def set_desk(state):
        if context_kind == "anonymous_native":
            hass.states.async_set(desk, state, {"brightness": 120} if state == "on" else {},
                                  context=Context())
            report_group()
        else:
            context = (Context(user_id="manual") if context_kind == "direct_user"
                       else Context(parent_id=Context().id))
            await hass.services.async_call("light", "turn_" + state, {"entity_id": desk},
                                           blocking=True, context=context)
        await drain()

    def window_actions():
        return [state for state, entity in calls if entity == window]

    if other_when == "before_first_motion":
        await set_desk("on")
    hass.states.async_set(motion, "on")
    await tick(0)
    if other_when == "before_first_motion":
        assert window_actions() == []
        return
    try:
        assert window_actions() == ["on"]
        await tick(3)
        if other_when in ("mid_cycle", "recovered_before_repeat", "stale_group_off"):
            await set_desk("on")
        await tick(48)
        await tick(0.2)
        # An independently lit Desk does not take ownership of the Window.
        # The current auto-owned Window must finish normal shutdown.
        assert window_actions() == ["on", "off"]
        assert hass.states.is_state(hold, "off")
        if other_when == "between_cycles":
            await set_desk("on")
        elif other_when == "stale_group_off":
            assert hass.states.is_state(desk, "on")
            hass.states.async_set(group, "off", {"entity_id": members})
            await drain()
        elif other_when == "group_unknown":
            hass.states.async_set(group, "unknown", {"entity_id": members})
            await drain()
        elif other_when == "recovered_before_repeat":
            await set_desk("off")

        # Motion is still ON; every new cycle must recheck the room.
        await tick(5)
        expected_repeat = other_when in ("recovered_before_repeat", "unavailable_member")
        assert window_actions() == ["on", "off"] + (["on"] if expected_repeat else [])
        assert hass.states.is_state(hold, "off")
        if other_when in ("mid_cycle", "between_cycles", "stale_group_off"):
            assert hass.states.is_state(desk, "on")
    finally:
        await hass.services.async_call("automation", "turn_off", {"entity_id": automation}, blocking=True)
        await hass.async_block_till_done()


@pytest.mark.parametrize("master_initial", ["on", "off"])
@pytest.mark.parametrize("target", ["light.bedroom_lights", "light.window_light"])
@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_idle_homekit_off_preserves_sleep_manual_intent(
    hass, late_night_dim_light_config, input_boolean_service_calls, freezer,
    master_initial, target,
):
    """Native HomeKit event + same userless service context, not HA UI context."""
    import asyncio
    from homeassistant.core import Context
    from homeassistant.helpers.entity import entity_sources

    hold = "input_boolean.bedroom_night_light_manual_hold"
    master = "input_boolean.automations_enabled"
    sleep = "input_boolean.sleeping_mode"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    group = "light.bedroom_lights"
    members = [window, "light.desk_light", "light.bed_light", "light.tv_light"]
    automation = "automation.bedroom_late_night_dim_light_mode"
    for entity, state in {
        master: master_initial, sleep: "on", "input_boolean.focus_mode": "off",
        hold: "off", motion: "off", **{m: "off" for m in members},
    }.items():
        hass.states.async_set(entity, state)
    hass.states.async_set(window, "on", NIGHT_ATTRS)
    entity_sources(hass)[group] = {"domain": "group"}
    hass.states.async_set(group, "on", {"entity_id": members})
    calls = []

    async def light_off(call):
        calls.append(call.service)
        for member in members if target == group else [window]:
            hass.states.async_set(member, "off", context=call.context)
        hass.states.async_set(group, "off", {"entity_id": members}, context=call.context)

    async def light_on(call):
        calls.append(call.service)
        hass.states.async_set(window, "on", NIGHT_ATTRS, context=call.context)
        hass.states.async_set(group, "on", {"entity_id": members}, context=call.context)

    hass.services.async_register("light", "turn_off", light_off)
    hass.services.async_register("light", "turn_on", light_on)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    async def drain():
        for _ in range(80):
            await asyncio.sleep(0)

    # HomeKit Bridge async_call_service creates exactly this Context and emits
    # the dedicated event before calling the corresponding light service.
    ctx = Context()
    hass.bus.async_fire("homekit_state_change", {
        "entity_id": target, "service": "turn_off", "value": "Set state to False",
    }, context=ctx)
    await hass.services.async_call("light", "turn_off", {"entity_id": target}, context=ctx, blocking=True)
    await drain()
    assert hass.states.is_state(hold, "on")
    hass.states.async_set(master, "on")
    hass.states.async_set(motion, "on")
    await drain()
    assert calls == ["turn_off"]
    assert hass.states.is_state(window, "off")
    # A genuine new Sleep session clears the hold and permits normal motion.
    hass.states.async_set(sleep, "off")
    await drain()
    hass.states.async_set(sleep, "on")
    await drain()
    assert hass.states.is_state(hold, "off")
    hass.states.async_set(motion, "off")
    await drain()
    hass.states.async_set(motion, "on")
    await drain()
    assert calls == ["turn_off", "turn_on"]
    await hass.services.async_call("automation", "turn_off", {"entity_id": automation}, blocking=True)
    await hass.async_block_till_done()


@pytest.mark.parametrize("target,service,sleep,expected", [
    ("light.bedroom_lights", "turn_on", "on", "on"),
    ("light.bedroom_lights", "toggle", "on", "on"),
    ("light.other", "turn_off", "on", "off"),
    ("light.bedroom_lights", "unrelated_service", "on", "off"),
    ("light.bedroom_lights", "turn_off", "off", "off"),
])
async def test_homekit_hold_only_explicit_relevant_sleep_intent(
    hass, late_night_dim_light_config, input_boolean_service_calls,
    target, service, sleep, expected,
):
    from homeassistant.core import Context
    hold = "input_boolean.bedroom_night_light_manual_hold"
    for entity, state in {
        "input_boolean.automations_enabled": "off", "input_boolean.sleeping_mode": sleep,
        "input_boolean.focus_mode": "off", hold: "off", "light.window_light": "off",
        "light.bedroom_lights": "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    # The dedicated event represents intent before delayed hardware feedback.
    hass.bus.async_fire("homekit_state_change", {"entity_id": target, "service": service}, context=Context())
    await hass.async_block_till_done()
    assert hass.states.is_state(hold, expected)


@pytest.mark.parametrize("subsequent_motion", ["stays_on", "new_off", "off_on_off", "manual_takeover"])
@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
async def test_returning_motion_during_final_intent_drain_keeps_original_cycle(
    hass, late_night_dim_light_config, light_service_calls, input_boolean_service_calls, freezer,
    subsequent_motion,
):
    import asyncio
    from homeassistant.core import Context
    hold = "input_boolean.bedroom_night_light_manual_hold"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    window = "light.window_light"
    automation = "automation.bedroom_late_night_dim_light_mode"
    for entity, state in {
        "input_boolean.sleeping_mode": "on", hold: "off", "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off", window: "off", "light.bedroom_lights": "off", motion: "off",
    }.items():
        hass.states.async_set(entity, state)
    assert await async_setup_component(hass, "automation", late_night_dim_light_config)
    await hass.async_block_till_done()
    async def drain():
        for _ in range(80):
            await asyncio.sleep(0)
    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()
    def services():
        return [c.service for c in light_service_calls]

    hass.states.async_set(motion, "on")
    await tick(0)
    await tick(3)
    hass.states.async_set(motion, "off")
    await drain()
    await tick(2.1)  # original 2s off debounce completed; 150ms drain started
    assert services() == ["turn_on"]
    hass.states.async_set(motion, "on")
    await drain()
    await tick(0.2)
    assert services() == ["turn_on"]   # stale vacancy cannot cause off/on blink
    assert hass.states.is_state(window, "on")
    assert hass.states.is_state(hold, "off")

    if subsequent_motion == "manual_takeover":
        # A manual command during the replacement wait still takes precedence.
        hass.bus.async_fire("homekit_state_change", {
            "entity_id": "light.bedroom_lights", "service": "turn_on",
        }, context=Context())
        await drain()
        await tick(50)
        assert services() == ["turn_on"]
        assert hass.states.is_state(hold, "on")
        assert hass.states.is_state(window, "on")
    elif subsequent_motion in ("new_off", "off_on_off"):
        hass.states.async_set(motion, "off")
        await drain()
        if subsequent_motion == "off_on_off":
            await tick(1)
            hass.states.async_set(motion, "on")
            await tick(0.1)
            hass.states.async_set(motion, "off")
            await drain()
            # The current off edge differs from the preceding debounce epoch.
            await tick(1)
            await tick(0.2)
            assert services() == ["turn_on"]
            await tick(0.9)
        else:
            await tick(1.9)
            assert services() == ["turn_on"]
            await tick(0.2)
        await tick(0.2)
        # The fresh continuous off interval earns an ordinary, final shutdown.
        assert services() == ["turn_on", "turn_off"]
        assert hass.states.is_state(hold, "off")
        await tick(5)
        assert services() == ["turn_on", "turn_off"]
    else:
        # Motion remains on, but the original 50s cap must not restart.
        await tick(44.6)  # 49.9s since original ON
        assert services() == ["turn_on"]
        await tick(0.2)
        await tick(0.2)
        assert services() == ["turn_on", "turn_off"]
        await tick(5)
        assert services() == ["turn_on", "turn_off", "turn_on"]
        assert hass.states.is_state(hold, "off")
    await hass.services.async_call("automation", "turn_off", {"entity_id": automation}, blocking=True)
    await hass.async_block_till_done()
