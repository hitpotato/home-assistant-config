"""F06: TV power is independent of Cast. All events are synthetic."""

import asyncio
from datetime import timedelta

import pytest
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

POWER = "media_player.bedroom_sony_tv_remote"
CAST = "media_player.sony_tv"
ROOM = "binary_sensor.bedroom_occupancy"
HOLD = "timer.bedroom_occupancy_hold"
MOTION = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"


@pytest.fixture
async def room(hass, bedroom_timer_config, bedroom_template_config, automations_yaml,
               light_service_calls, input_boolean_service_calls):
    async def start(power, cast="off"):
        hass.states.async_set("input_boolean.automations_enabled", "on")
        for name in ("sleeping_mode", "focus_mode", "bedroom_sleep_override_active",
                     "bedroom_focus_override_active"):
            hass.states.async_set("input_boolean." + name, "off")
        hass.states.async_set(MOTION, "off")
        hass.states.async_set("switch.grillplats_plug", "off")
        hass.states.async_set("light.bedroom_lights", "on")
        hass.states.async_set(POWER, power)
        hass.states.async_set(CAST, cast)
        assert await async_setup_component(hass, "timer", bedroom_timer_config)
        assert await async_setup_component(hass, "template", bedroom_template_config)
        await hass.async_block_till_done()
        rules = [a for a in automations_yaml if a["id"] in ("1774000000000", "1773026091419")]
        assert len(rules) == 2
        assert await async_setup_component(hass, "automation", {"automation": rules})
        await hass.async_block_till_done()
        return light_service_calls

    return start


@pytest.mark.parametrize("power,cast,occupied", [
    ("on", "off", "on"), ("on", "idle", "on"), ("off", "playing", "off"),
    ("unknown", "playing", "off"), ("unavailable", "paused", "off"),
])
async def test_power_not_cast_drives_occupancy(hass, room, power, cast, occupied):
    await room(power, cast)
    assert hass.states.is_state(ROOM, occupied)
    hass.states.async_set(CAST, "playing" if cast == "off" else "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(HOLD, "idle")
    assert hass.states.is_state(ROOM, occupied)


@pytest.mark.parametrize("before,after", [("on", "off"), ("off", "on")])
async def test_power_edge_starts_hold_once(hass, room, before, after):
    await room(before)
    hass.states.async_set(POWER, after)
    await hass.async_block_till_done()
    assert hass.states.is_state(HOLD, "active")
    assert hass.states.get(HOLD).attributes["duration"] == "1:30:00"
    await hass.services.async_call("timer", "cancel", {"entity_id": HOLD}, blocking=True)
    hass.states.async_set(POWER, after, {"volume_level": 0.4})
    await hass.async_block_till_done()
    assert hass.states.is_state(HOLD, "idle")


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("power", ["on", "unknown", "unavailable", "off"])
async def test_vacancy_needs_confirmed_power_off(hass, room, power, freezer):
    calls = await room(power, "idle" if power == "off" else "off")
    # Exercise the final guard independently of a possibly stale room template.
    hass.states.async_set(ROOM, "on")
    await hass.async_block_till_done()
    hass.states.async_set(ROOM, "off")
    await hass.async_block_till_done()
    await asyncio.sleep(0)
    await hass.async_block_till_done()
    now = dt_util.utcnow() + timedelta(seconds=61)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    assert [c.service for c in calls] == (["turn_off"] if power == "off" else [])


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("lost", ["unknown", "unavailable"])
@pytest.mark.parametrize("recovered", ["on", "off"])
async def test_outage_is_not_power_cycle(hass, room, lost, recovered, freezer):
    calls = await room("on")
    assert hass.states.is_state(ROOM, "on")
    hass.states.async_set(POWER, lost)
    await hass.async_block_till_done()
    assert hass.states.is_state(ROOM, "off")
    assert hass.states.is_state(HOLD, "idle")
    now = dt_util.utcnow() + timedelta(seconds=59)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    hass.states.async_set(POWER, recovered)
    await hass.async_block_till_done()
    assert hass.states.is_state(ROOM, recovered)
    assert hass.states.is_state(HOLD, "idle")
    now = dt_util.utcnow() + timedelta(seconds=2)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    assert not calls  # Only two seconds of confirmed inactivity after recovery.
    if recovered == "off":
        hass.states.async_set(POWER, "on")
        await hass.async_block_till_done()
        hass.states.async_set(POWER, "off")
        await hass.async_block_till_done()
        assert hass.states.is_state(HOLD, "active")
        await hass.services.async_call("timer", "finish", {"entity_id": HOLD}, blocking=True)
        await hass.async_block_till_done()
        assert hass.states.is_state(ROOM, "off")
        # Let the template's state listener arm the new vacancy interval.
        await asyncio.sleep(0)
        await hass.async_block_till_done()
        now = dt_util.utcnow() + timedelta(seconds=61)
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
        assert [c.service for c in calls] == ["turn_off"]
