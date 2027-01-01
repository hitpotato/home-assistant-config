from __future__ import annotations

from datetime import timedelta
from typing import Any
import pytest
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed


def test_late_night_dim_light_config_brightness_pct_10(
    late_night_dim_light_config: dict[str, Any],
) -> None:
    """Verify Late-Night Dim Light Mode specifies brightness_pct: 10 and 2200K."""
    actions = late_night_dim_light_config["automation"][0]["actions"]
    repeat_seq = next(action["repeat"]["sequence"] for action in actions if "repeat" in action)
    turn_on_action = repeat_seq[0]
    assert turn_on_action["action"] == "light.turn_on"
    assert turn_on_action["data"]["brightness_pct"] == 10
    assert turn_on_action["data"]["color_temp_kelvin"] == 2200
    assert turn_on_action["data"]["transition"] == 2
    assert turn_on_action["target"]["entity_id"] == "light.window_light"


async def test_late_night_dim_light_executes_service_call(
    hass,
    late_night_dim_light_config,
    light_service_calls,
    input_boolean_service_calls,
) -> None:
    """Turn on window light at 10% brightness and 2200K during sleep when motion is detected."""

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
    assert turn_on_calls[0].data.get("brightness_pct") == 10
    assert turn_on_calls[0].data.get("color_temp_kelvin") == 2200
    assert turn_on_calls[0].data.get("transition") == 2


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
        hass.states.async_set("light.window_light", "on", context=call.context)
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
        hass.states.async_set("light.window_light", "on", context=call.context)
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
        hass.states.async_set(window, "on", {"brightness": 26}, context=call.context)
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
            hass.states.async_set(window, "on", context=call.context)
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
    freezer.tick(timedelta(seconds=65))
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
    await tick(51)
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
