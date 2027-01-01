from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from homeassistant.setup import async_setup_component


def _fire_hold_timer_finished(hass) -> None:
    """Fire the same event Home Assistant emits when the hold timer completes."""
    hass.bus.async_fire(
        "timer.finished",
        {
            "entity_id": "timer.bedroom_occupancy_hold",
        },
    )


async def test_grillplats_plug_keeps_bedroom_occupied(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_template_config,
) -> None:
    """Treat grillplats_plug as a positive occupancy signal."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    await hass.async_block_till_done()

    # No motion and no active TV, but the plug is on.
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    hass.states.async_set("media_player.bedroom_sony_tv_remote", "off")
    hass.states.async_set("switch.grillplats_plug", "on")
    hass.states.async_set("binary_sensor.myggbett_door_window_sensor_door", "on")
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.bedroom_activity").state == "off"
    assert hass.states.get("binary_sensor.bedroom_occupancy").state == "on"


async def test_sony_tv_keeps_bedroom_occupied(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_template_config,
) -> None:
    """Treat active media_player.bedroom_sony_tv_remote as a positive occupancy signal."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    await hass.async_block_till_done()

    # No motion and plug is off, but TV is on.
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    hass.states.async_set("media_player.bedroom_sony_tv_remote", "on")
    hass.states.async_set("switch.grillplats_plug", "off")
    hass.states.async_set("binary_sensor.myggbett_door_window_sensor_door", "on")
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.bedroom_activity").state == "off"
    assert hass.states.get("binary_sensor.bedroom_occupancy").state == "on"


async def test_all_inactive_signals_clear_bedroom_occupancy(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_template_config,
) -> None:
    """Turn occupancy off when no positive signal remains."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    await hass.async_block_till_done()

    # This leaves every positive branch false:
    # - no motion
    # - inactive TV
    # - plug off
    # - door closed, but the hold timer is still idle
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    hass.states.async_set("media_player.bedroom_sony_tv_remote", "off")
    hass.states.async_set("switch.grillplats_plug", "off")
    hass.states.async_set("binary_sensor.myggbett_door_window_sensor_door", "off")
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "idle"
    assert hass.states.get("binary_sensor.bedroom_activity").state == "off"
    assert hass.states.get("binary_sensor.bedroom_occupancy").state == "off"


@pytest.mark.parametrize("motion", ["off", "unknown", "unavailable", "on"])
async def test_vacancy_requires_confirmed_inactivity(
    hass, automations_yaml, light_service_calls, input_boolean_service_calls, motion
):
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    for entity, value in {
        "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off",
        "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off",
        "binary_sensor.bedroom_occupancy": "on",
        "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy": motion,
        "switch.grillplats_plug": "off",
        "media_player.bedroom_sony_tv_remote": "off",
        "timer.bedroom_occupancy_hold": "idle",
        "light.bedroom_lights": "on",
    }.items():
        hass.states.async_set(entity, value)
    assert await async_setup_component(hass, "automation", {"automation": [rule]})
    hass.states.async_set("binary_sensor.bedroom_occupancy", "off")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    expected = ["turn_off"] if motion == "off" else []
    assert [call.service for call in light_service_calls] == expected
    auto_on_calls = [call for call in input_boolean_service_calls
                     if "input_boolean.bedroom_auto_on_enabled" in call.data.get("entity_id", [])]
    assert len(auto_on_calls) == len(expected)


async def test_active_hold_timer_keeps_bedroom_occupied(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_template_config,
) -> None:
    """Keep bedroom occupancy on while the hold timer is active regardless of door state."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    await hass.async_block_till_done()

    # No direct activity signals remain, so this isolates the hold-timer branch.
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    hass.states.async_set("media_player.bedroom_sony_tv_remote", "off")
    hass.states.async_set("switch.grillplats_plug", "off")
    # Door is open
    hass.states.async_set("binary_sensor.myggbett_door_window_sensor_door", "on")
    await hass.async_block_till_done()

    await hass.services.async_call(
        "timer",
        "start",
        {
            "entity_id": "timer.bedroom_occupancy_hold",
            "duration": "01:30:00",
        },
        blocking=True,
    )
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "active"
    assert hass.states.get("binary_sensor.bedroom_activity").state == "off"
    assert hass.states.get("binary_sensor.bedroom_occupancy").state == "on"


async def test_reenabling_automations_with_light_on_restarts_hold_timer(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_hold_timer_automation_config,
) -> None:
    """Restart the hold timer when automations come back while the bedroom light is already on."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(
        hass, "automation", bedroom_hold_timer_automation_config
    )
    await hass.async_block_till_done()

    hass.states.async_set("input_boolean.automations_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "on")
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "idle"

    hass.states.async_set("input_boolean.automations_enabled", "on")
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "active"


async def test_hold_timer_finished_restarts_when_raw_motion_is_still_on(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_hold_timer_automation_config,
) -> None:
    """The 90-minute check should keep the hold alive if motion is still present."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(
        hass, "automation", bedroom_hold_timer_automation_config
    )
    await hass.async_block_till_done()

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "on")
    hass.states.async_set("light.bedroom_lights", "on")
    await hass.async_block_till_done()

    _fire_hold_timer_finished(hass)
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "active"

    turn_on_calls = [c for c in light_service_calls if c.domain == "light" and c.service == "turn_on" and "light.bedroom_lights" in c.data.get("entity_id", [])]
    assert len(turn_on_calls) == 0


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("override", ["sleep", "focus", None])
async def test_hold_timer_finished_turns_lights_back_on_when_motion_still_present(
    override,
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_hold_timer_automation_config,
) -> None:
    """Keep renewing occupancy without overriding a mode transition."""
    for mode in ("sleep", "focus"):
        hass.states.async_set(f"input_boolean.bedroom_{mode}_override_active",
                              "on" if mode == override else "off")

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(
        hass, "automation", bedroom_hold_timer_automation_config
    )
    await hass.async_block_till_done()

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "off")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "on")
    await hass.async_block_till_done()

    _fire_hold_timer_finished(hass)
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "active"

    turn_on_calls = [c for c in light_service_calls if c.domain == "light" and c.service == "turn_on" and "light.bedroom_lights" in c.data.get("entity_id", [])]
    if override:
        assert not turn_on_calls
        return
    assert len(turn_on_calls) >= 1
    assert "brightness_pct" in turn_on_calls[-1].data
    assert "color_temp_kelvin" in turn_on_calls[-1].data


async def test_hold_timer_finished_does_not_restart_when_raw_motion_is_off(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_hold_timer_automation_config,
) -> None:
    """If no motion remains at the 90-minute check, normal vacancy can proceed."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(
        hass, "automation", bedroom_hold_timer_automation_config
    )
    await hass.async_block_till_done()

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")
    await hass.async_block_till_done()

    _fire_hold_timer_finished(hass)
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "idle"

    turn_on_calls = [c for c in light_service_calls if c.domain == "light" and c.service == "turn_on" and "light.bedroom_lights" in c.data.get("entity_id", [])]
    assert len(turn_on_calls) == 0


async def test_reenabling_automations_with_light_off_keeps_hold_timer_idle(
    hass,
    light_service_calls,
    input_boolean_service_calls,
    bedroom_timer_config,
    bedroom_hold_timer_automation_config,
) -> None:
    """Do not restart the hold timer when automations come back and the room light is off."""

    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(
        hass, "automation", bedroom_hold_timer_automation_config
    )
    await hass.async_block_till_done()

    hass.states.async_set("input_boolean.automations_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    await hass.async_block_till_done()

    hass.states.async_set("input_boolean.automations_enabled", "on")
    await hass.async_block_till_done()

    assert hass.states.get("timer.bedroom_occupancy_hold").state == "idle"


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("outage", ["unavailable", "unknown"])
async def test_motion_outage_then_new_occupancy_cycle(
    hass, automations_yaml, bedroom_timer_config, bedroom_template_config,
    input_boolean_service_calls, light_service_calls, outage, freezer
):
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    occupancy = "binary_sensor.bedroom_occupancy"

    async def wait_occupancy(state):
        # Activity and the dependent template settle on different loop turns.
        async with asyncio.timeout(2):
            while not hass.states.is_state(occupancy, state):
                await asyncio.sleep(0)
        await hass.async_block_till_done()
        await asyncio.sleep(0)
        await hass.async_block_till_done()

    for entity in ("media_player.bedroom_sony_tv_remote", "switch.grillplats_plug", "input_boolean.sleeping_mode",
                   "input_boolean.focus_mode", "input_boolean.bedroom_sleep_override_active",
                   "input_boolean.bedroom_focus_override_active"):
        hass.states.async_set(entity, "off")
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("light.bedroom_lights", "on")
    hass.states.async_set(motion, "on")
    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    rules = [a for a in automations_yaml if a["id"] in ("1773026091419", "1774000000000")]
    assert await async_setup_component(hass, "automation", {"automation": rules})
    await hass.async_block_till_done()
    assert hass.states.is_state(occupancy, "on")
    hass.states.async_set(motion, outage)
    await wait_occupancy("off")
    now = dt_util.utcnow() + timedelta(seconds=61)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    assert not light_service_calls
    hass.states.async_set(motion, "on")
    await wait_occupancy("on")
    assert hass.states.is_state("timer.bedroom_occupancy_hold", "active")
    hass.states.async_set(motion, "off")
    await hass.services.async_call("timer", "finish", {"entity_id": "timer.bedroom_occupancy_hold"},
                                   blocking=True)
    await wait_occupancy("off")
    assert not light_service_calls
    now = dt_util.utcnow() + timedelta(seconds=61)
    freezer.move_to(now)
    async_fire_time_changed(hass, now)
    await hass.async_block_till_done()
    assert [call.service for call in light_service_calls] == ["turn_off"]

async def test_plug_attribute_only_update_does_not_restart_hold(hass, bedroom_timer_config, bedroom_hold_timer_automation_config):
    plug = "switch.grillplats_plug"
    timer = "timer.bedroom_occupancy_hold"
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(plug, "off", {"power": 0})
    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "automation", bedroom_hold_timer_automation_config)
    await hass.async_block_till_done()
    hass.states.async_set(plug, "on", {"power": 10})
    await hass.async_block_till_done()
    assert hass.states.is_state(timer, "active")
    await hass.services.async_call("timer", "cancel", {"entity_id": timer}, blocking=True)
    await hass.async_block_till_done()
    hass.states.async_set(plug, "on", {"power": 11})
    await hass.async_block_till_done()
    assert hass.states.is_state(timer, "idle")


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("sensor", ["binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "media_player.bedroom_sony_tv_remote", "switch.grillplats_plug"])
@pytest.mark.parametrize("invalid", ["unknown", "unavailable"])
@pytest.mark.parametrize("recovery_second", [55, 75])
async def test_pending_vacancy_restarts_after_sensor_recovery(hass, automations_yaml, light_service_calls, input_boolean_service_calls, sensor, invalid, recovery_second, freezer):
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    room = "binary_sensor.bedroom_occupancy"
    for entity, value in {
        "input_boolean.automations_enabled": "on", "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off", "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off", "input_boolean.bedroom_auto_on_enabled": "off",
        room: "on", "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy": "off",
        "media_player.bedroom_sony_tv_remote": "off", "switch.grillplats_plug": "off",
        "timer.bedroom_occupancy_hold": "idle",
        "light.bedroom_lights": "on",
    }.items():
        hass.states.async_set(entity, value)
    assert await async_setup_component(hass, "automation", {"automation": [rule]})
    await hass.async_block_till_done()
    t0 = dt_util.utcnow()
    async def at(second):
        now = t0 + timedelta(seconds=second)
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()
    hass.states.async_set(room, "off")
    await hass.async_block_till_done()
    await at(10)
    hass.states.async_set(sensor, invalid)
    await hass.async_block_till_done()
    await at(recovery_second)
    assert not light_service_calls
    hass.states.async_set(sensor, "off")
    await hass.async_block_till_done()
    await at(recovery_second + 59)
    assert not light_service_calls
    await at(recovery_second + 61)
    assert [c.service for c in light_service_calls] == ["turn_off"]
    assert hass.states.is_state("input_boolean.bedroom_auto_on_enabled", "on")



@pytest.mark.parametrize("entity,value", [("input_boolean.automations_enabled", "off"), ("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "off")])
async def test_hold_rechecks_guard_after_timer_service(hass, bedroom_hold_timer_automation_config, bedroom_timer_config, input_boolean_service_calls, light_service_calls, entity, value):
    for name, state in {"input_boolean.automations_enabled":"on", "input_boolean.bedroom_auto_on_enabled":"on", "input_boolean.sleeping_mode":"off", "input_boolean.focus_mode":"off", "input_boolean.bedroom_sleep_override_active":"off", "input_boolean.bedroom_focus_override_active":"off", "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy":"on", "light.bedroom_lights":"off", "sensor.myggspray_wrlss_mtn_sensor_illuminance":"5"}.items():
        hass.states.async_set(name, state)
    assert await async_setup_component(hass, "timer", bedroom_timer_config)
    assert await async_setup_component(hass, "automation", bedroom_hold_timer_automation_config)
    await hass.async_block_till_done()
    calls = []
    async def interrupted(call):
        calls.append(call)
        hass.states.async_set(entity, value)
        await asyncio.sleep(0)
    hass.services.async_register("timer", "start", interrupted)
    _fire_hold_timer_finished(hass)
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert not light_service_calls


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("scenario", ["already_vacant", "reoccupied", "master_cycle"])
async def test_vacancy_recovery_needs_current_real_vacancy_episode(
    hass, automations_yaml, light_service_calls, input_boolean_service_calls, scenario, freezer
):
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    room = "binary_sensor.bedroom_occupancy"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    master = "input_boolean.automations_enabled"
    pending = "input_boolean.bedroom_vacancy_pending"
    for entity, value in {
        master: "on", "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off", "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off", "input_boolean.bedroom_auto_on_enabled": "off",
        room: "off" if scenario == "already_vacant" else "on",
        motion: "off", "media_player.bedroom_sony_tv_remote": "off",
        "switch.grillplats_plug": "off", pending: "off", "light.bedroom_lights": "on",
        "timer.bedroom_occupancy_hold": "idle",
    }.items():
        hass.states.async_set(entity, value)
    assert await async_setup_component(hass, "automation", {"automation": [rule]})
    await hass.async_block_till_done()
    t0 = dt_util.utcnow()

    async def at(second):
        now = t0 + timedelta(seconds=second)
        freezer.move_to(now)
        async_fire_time_changed(hass, now)
        await hass.async_block_till_done()

    if scenario != "already_vacant":
        hass.states.async_set(room, "off")
        await hass.async_block_till_done()
        assert hass.states.is_state(pending, "on")
    await at(10)
    hass.states.async_set(motion, "unavailable")
    await hass.async_block_till_done()
    await at(20)
    if scenario == "reoccupied":
        hass.states.async_set(room, "on")
        await hass.async_block_till_done()
    elif scenario == "master_cycle":
        hass.states.async_set(master, "off")
        await hass.async_block_till_done()
        await at(25)
        hass.states.async_set(master, "on")
        await hass.async_block_till_done()
    await at(30)
    hass.states.async_set(motion, "off")
    await hass.async_block_till_done()
    await at(100)
    assert hass.states.is_state(pending, "off")
    assert not light_service_calls
    assert hass.states.is_state("input_boolean.bedroom_auto_on_enabled", "off")
    # A subsequent actual occupied->vacant edge can form a new episode.
    await at(101)
    hass.states.async_set(room, "on")
    await hass.async_block_till_done()
    await at(102)
    hass.states.async_set(room, "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(pending, "on")
    for _ in range(20):
        await asyncio.sleep(0)
    await hass.async_block_till_done()
    await at(161)
    assert not light_service_calls
    await at(164)
    assert [c.service for c in light_service_calls] == ["turn_off"], (
        hass.states.get(pending), [(c.service, c.data) for c in input_boolean_service_calls],
        [(e, hass.states.get(e).state) for e in (room, motion, master)]
    )


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("outage", ["unknown", "unavailable"])
async def test_hold_timer_outage_is_not_confirmed_vacancy(
    hass, automations_yaml, bedroom_template_config, input_boolean_service_calls,
    light_service_calls, outage, freezer,
):
    """Exercise the actual occupancy template while the hold timer is unreadable."""
    room = "binary_sensor.bedroom_occupancy"
    timer = "timer.bedroom_occupancy_hold"
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    for entity, value in {
        "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off",
        "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off",
        "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy": "off",
        "media_player.bedroom_sony_tv_remote": "off",
        "switch.grillplats_plug": "off",
        "light.bedroom_lights": "on",
        timer: "active",
    }.items():
        hass.states.async_set(entity, value)
    assert await async_setup_component(hass, "template", bedroom_template_config)
    assert await async_setup_component(hass, "automation", {"automation": [rule]})
    await hass.async_block_till_done()
    assert hass.states.is_state(room, "on")
    epoch = dt_util.utcnow()

    async def at(seconds):
        freezer.move_to(epoch + timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        for _ in range(20):
            await asyncio.sleep(0)

    hass.states.async_set(timer, outage)
    await at(0)
    assert hass.states.is_state(room, "off")
    await at(61)
    assert not light_service_calls
    hass.states.async_set(timer, "idle")
    await at(61)
    await at(120)
    assert not light_service_calls
    await at(123)
    assert [call.service for call in light_service_calls] == ["turn_off"]


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("interruption", ["pending_clear", "light_service"])
async def test_vacancy_interruption_during_service_reaches_safe_completion(
    hass, automations_yaml, input_boolean_service_calls, light_service_calls,
    interruption, freezer,
):
    room = "binary_sensor.bedroom_occupancy"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    pending = "input_boolean.bedroom_vacancy_pending"
    auto = "input_boolean.bedroom_auto_on_enabled"
    light = "light.bedroom_lights"
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    for entity, value in {
        "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off",
        "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off",
        "media_player.bedroom_sony_tv_remote": "off",
        "switch.grillplats_plug": "off",
        "timer.bedroom_occupancy_hold": "idle",
        room: "on",
        motion: "off",
        pending: "off",
        auto: "off",
        light: "on",
    }.items():
        hass.states.async_set(entity, value)
    outages = []

    async def clear_pending(call):
        assert call.data["entity_id"] == [pending]
        if interruption == "pending_clear" and not outages:
            outages.append("pending")
            hass.states.async_set(motion, "unavailable")
        hass.states.async_set(pending, "off", context=call.context)

    async def switch_light(call):
        assert hass.states.is_state(motion, "off")
        light_service_calls.append(call)
        if interruption == "light_service" and not outages:
            outages.append("light")
            hass.states.async_set(motion, "unavailable")
        hass.states.async_set(light, "off", context=call.context)

    hass.services.async_register("input_boolean", "turn_off", clear_pending)
    hass.services.async_register("light", "turn_off", switch_light)
    assert await async_setup_component(hass, "automation", {"automation": [rule]})
    await hass.async_block_till_done()
    epoch = dt_util.utcnow()

    async def at(seconds):
        freezer.move_to(epoch + timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        await hass.async_block_till_done()
        for _ in range(20):
            await asyncio.sleep(0)

    hass.states.async_set(room, "off")
    await at(0)
    assert hass.states.is_state(pending, "on")
    await at(61)
    assert outages
    if interruption == "light_service":
        assert hass.states.is_state(auto, "off")
        assert hass.states.is_state(pending, "on")
    else:
        assert hass.states.is_state(auto, "on")
        assert hass.states.is_state(pending, "off")
    assert len(light_service_calls) == 1

    hass.states.async_set(motion, "off")
    await at(61)
    await at(120)
    assert len(light_service_calls) == 1
    await at(123)
    assert len(light_service_calls) == (2 if interruption == "light_service" else 1)
    assert hass.states.is_state(auto, "on")
    assert hass.states.is_state(pending, "off")


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("case", [
    "changed_reload", "unchanged_reload", "self_reenable",
    "missed_room_edge", "raw_outage", "no_pending",
])
async def test_f05_rearm_after_actual_reattachment(
    hass, automations_yaml, input_boolean_service_calls, light_service_calls,
    freezer, case,
):
    """Use real reload and automation enable/disable; preserve the real vacancy latch."""
    from copy import deepcopy
    from unittest.mock import patch

    room = "binary_sensor.bedroom_occupancy"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    pending = "input_boolean.bedroom_vacancy_pending"
    auto = "input_boolean.bedroom_auto_on_enabled"
    automation = "automation.bedroom_safe_auto_off_when_vacant"
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    config = {"automation": [rule]}
    for entity, value in {
        "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off",
        "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off",
        "input_boolean.bedroom_night_light_manual_hold": "off",
        "media_player.bedroom_sony_tv_remote": "off",
        "switch.grillplats_plug": "off",
        "timer.bedroom_occupancy_hold": "idle",
        room: "off" if case == "no_pending" else "on",
        motion: "off",
        pending: "off",
        auto: "off",
        "light.bedroom_lights": "on",
    }.items():
        hass.states.async_set(entity, value)
    assert await async_setup_component(hass, "automation", config)
    await hass.async_block_till_done()
    epoch = dt_util.utcnow()

    async def drain():
        for _ in range(40):
            await asyncio.sleep(0)

    async def at(second):
        freezer.move_to(epoch + timedelta(seconds=second))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    if case != "no_pending":
        await at(1)
        hass.states.async_set(room, "off")
        await drain()
        assert hass.states.is_state(pending, "on")
    await at(20)
    if case in ("self_reenable", "missed_room_edge"):
        await hass.services.async_call(
            "automation", "turn_off", {"entity_id": automation}, blocking=True
        )
        await drain()
        if case == "missed_room_edge":
            await at(25)
            hass.states.async_set(room, "on")
            await drain()
            await at(27)
            hass.states.async_set(room, "off")
            await drain()
        await at(30)
        await hass.services.async_call(
            "automation", "turn_on", {"entity_id": automation}, blocking=True
        )
    else:
        replacement = deepcopy(config)
        if case != "unchanged_reload":
            replacement["automation"][0]["description"] = "Actual F05 replacement"
        with patch("homeassistant.config.async_hass_config_yaml", return_value=replacement):
            await hass.services.async_call("automation", "reload", blocking=True)
    await drain()
    if case == "raw_outage":
        await at(40)
        hass.states.async_set(motion, "unavailable")
        await drain()
        await at(50)
        hass.states.async_set(motion, "off")
        await drain()
    if case in ("missed_room_edge", "no_pending"):
        await at(150)
        assert hass.states.is_state(pending, "off")
        assert hass.states.is_state(auto, "off")
        assert not light_service_calls
        return
    deadline = {"unchanged_reload": 61, "changed_reload": 80,
                "self_reenable": 90, "raw_outage": 110}[case]
    await at(deadline - 1)
    assert not light_service_calls
    await at(deadline + 1)
    await drain()
    assert [call.service for call in light_service_calls] == ["turn_off"]
    assert hass.states.is_state(auto, "on")
    assert hass.states.is_state(pending, "off")
    await at(deadline + 100)
    assert [call.service for call in light_service_calls] == ["turn_off"]


@pytest.mark.freeze_time("2026-05-05 18:30:00-07:00")
@pytest.mark.parametrize("case", [
    "failed_still_on", "failed_member_unknown", "failed_actual_off",
    "delayed_off", "failed_then_motion_unknown", "mode_changed",
    "mode_changed_after_service",
])
async def test_f05_service_failure_does_not_strand_preference_or_retry_blindly(
    hass, automations_yaml, input_boolean_service_calls, light_service_calls,
    caplog, freezer, case,
):
    """A real HA script handles transport exceptions and verifies reported off state."""
    from homeassistant.exceptions import HomeAssistantError

    room = "binary_sensor.bedroom_occupancy"
    motion = "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy"
    pending = "input_boolean.bedroom_vacancy_pending"
    auto = "input_boolean.bedroom_auto_on_enabled"
    group = "light.bedroom_lights"
    bed = "light.bed_light"
    desk = "light.desk_light"
    members = {"entity_id": [bed, desk]}
    rule = next(a for a in automations_yaml if a["id"] == "1773026091419")
    for entity, value in {
        "input_boolean.automations_enabled": "on",
        "input_boolean.focus_mode": "off",
        "input_boolean.sleeping_mode": "off",
        "input_boolean.bedroom_sleep_override_active": "off",
        "input_boolean.bedroom_focus_override_active": "off",
        "input_boolean.bedroom_night_light_manual_hold": "off",
        "media_player.bedroom_sony_tv_remote": "off",
        "switch.grillplats_plug": "off",
        "timer.bedroom_occupancy_hold": "idle",
        room: "on", motion: "off", pending: "off", auto: "off",
        bed: "on", desk: "on",
    }.items():
        hass.states.async_set(entity, value)
    hass.states.async_set(group, "on", members)

    async def physical_off(call):
        light_service_calls.append(call)
        if case == "failed_actual_off":
            for entity in (bed, desk):
                hass.states.async_set(entity, "off")
            hass.states.async_set(group, "off", members)
        elif case == "failed_member_unknown":
            hass.states.async_set(bed, "unavailable")
            hass.states.async_set(desk, "off")
            hass.states.async_set(group, "off", members)
        elif case == "failed_then_motion_unknown":
            hass.states.async_set(motion, "unavailable")
        elif case == "mode_changed":
            hass.states.async_set("input_boolean.focus_mode", "on")
        elif case in ("delayed_off", "mode_changed_after_service"):
            return
        raise HomeAssistantError("simulated Matter group-off transport error")

    hass.services.async_register("light", "turn_off", physical_off)
    assert await async_setup_component(hass, "automation", {"automation": [rule]})
    await hass.async_block_till_done()
    epoch = dt_util.utcnow()

    async def drain():
        for _ in range(50):
            await asyncio.sleep(0)

    async def at(second):
        freezer.move_to(epoch + timedelta(seconds=second))
        async_fire_time_changed(hass, dt_util.utcnow())
        await drain()

    await at(1)
    hass.states.async_set(room, "off")
    await drain()
    assert hass.states.is_state(pending, "on")
    await at(62)
    assert [call.service for call in light_service_calls] == ["turn_off"]
    if case == "failed_then_motion_unknown":
        assert hass.states.is_state(auto, "off")
        assert hass.states.is_state(pending, "on")
        # A fresh occupancy edge ends the episode, not a blind retry.
        await at(63)
        hass.states.async_set(room, "on")
        await drain()
        await at(130)
        assert hass.states.is_state(pending, "off")
        assert len(light_service_calls) == 1
        return
    if case == "mode_changed":
        assert hass.states.is_state(auto, "off")
    else:
        assert hass.states.is_state(auto, "on")
    if case == "delayed_off":
        await at(64)
        for entity in (bed, desk):
            hass.states.async_set(entity, "off")
        hass.states.async_set(group, "off", members)
        await drain()
    elif case == "mode_changed_after_service":
        await at(64)
        hass.states.async_set("input_boolean.focus_mode", "on")
        await drain()
    await at(70)
    assert hass.states.is_state(pending, "off")
    if case in ("failed_still_on", "failed_member_unknown"):
        assert "light shutdown was not confirmed" in caplog.text
    elif case in ("failed_actual_off", "delayed_off", "mode_changed_after_service"):
        assert "light shutdown was not confirmed" not in caplog.text
    await at(160)
    assert len(light_service_calls) == 1
