"""Use native HA timer restore and real occupancy/vacancy automations on startup."""

import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import State
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    mock_restore_cache,
)

TIMER = "timer.bedroom_occupancy_hold"
MASTER = "input_boolean.automations_enabled"
ROOM = "binary_sensor.bedroom_occupancy"
AUTO = "input_boolean.bedroom_auto_on_enabled"
PENDING = "input_boolean.bedroom_vacancy_pending"
GROUP = "light.bedroom_lights"


@pytest.mark.parametrize("saved", ["active", "expired", "paused", "missing"])
async def test_native_hold_timer_restore(
    hass,
    bedroom_timer_config,
    bedroom_template_config,
    automations_yaml,
    configuration_yaml,
    light_service_calls,
    freezer,
    saved,
):
    """Retain the original deadline; never infer vacancy from startup alone."""
    now = dt_util.utcnow().replace(microsecond=0)
    freezer.move_to(now)
    deadline = now + timedelta(minutes=40 if saved == "active" else -5)
    restored = [State(ROOM, "on"), State(PENDING, "on"), State(MASTER, "on"), State(AUTO, "off")]
    if saved != "missing":
        attrs = {"duration": "1:30:00", "remaining": "0:40:00"}
        if saved != "paused":
            attrs["finishes_at"] = deadline.isoformat()
        restored.append(State(TIMER, "paused" if saved == "paused" else "active", attrs))
    mock_restore_cache(hass, restored)

    # Native helper startup must discard the cached stale pending vacancy,
    # but preserve the actual user preference. No mocked helper service.
    assert await async_setup_component(hass, "input_boolean", {"input_boolean": configuration_yaml["input_boolean"]})
    assert hass.states.is_state(MASTER, "on")
    assert hass.states.is_state(AUTO, "off")
    assert hass.states.is_state(PENDING, "off")
    # All live presence signals are off; use synthetic device states only.
    for entity in (
        "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy",
        "media_player.bedroom_sony_tv_remote",
        "switch.grillplats_plug",
    ):
        hass.states.async_set(entity, "off")
    hass.states.async_set(GROUP, "on")

    # Native timer restore reads HA's saved state, not a mocked timer service.
    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    rules = [rule for rule in automations_yaml if rule["id"] in ("1773026091419", "1774000000000")]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()

    async def tick(seconds):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        for _ in range(50):
            await asyncio.sleep(0)

    expected_timer = {"active": "active", "paused": "paused"}.get(saved, "idle")
    assert hass.states.is_state(TIMER, expected_timer)
    assert hass.states.is_state(ROOM, "on" if saved == "active" else "off")
    if saved == "active":
        assert dt_util.parse_datetime(hass.states.get(TIMER).attributes["finishes_at"]) == deadline
    elif saved == "paused":
        assert hass.states.get(TIMER).attributes["remaining"] == "0:40:00"

    # Starting with inactive/unknown past presence is never a new vacancy edge.
    await tick(61)
    assert not light_service_calls
    assert hass.states.is_state(PENDING, "off")
    assert hass.states.is_state(AUTO, "off")

    if saved == "active":
        # A real end of a surviving timer makes occupancy transition on -> off.
        await tick((deadline - dt_util.utcnow()).total_seconds() - 1)
        assert hass.states.is_state(TIMER, "active")
        assert not light_service_calls
        await tick(1)
        assert hass.states.is_state(TIMER, "idle")
        assert hass.states.is_state(ROOM, "off")
        assert hass.states.is_state(PENDING, "on")
        await tick(59)
        assert not light_service_calls
        assert hass.states.is_state(AUTO, "off")
        await tick(1)
        assert [call.service for call in light_service_calls] == ["turn_off"]
        assert hass.states.is_state(GROUP, "off")
        assert hass.states.is_state(AUTO, "on")
        assert hass.states.is_state(PENDING, "off")
