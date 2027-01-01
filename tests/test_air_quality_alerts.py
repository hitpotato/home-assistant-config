from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


@pytest.fixture(autouse=True)
async def alert_helpers(hass, configuration_yaml):
    for domain in ("input_text", "template"):
        assert await async_setup_component(hass, domain, {domain: configuration_yaml[domain]})
    await hass.async_block_till_done()


async def test_pm25_alert_triggers_notification_when_above_threshold(
    hass,
    pm25_alert_config,
    notify_service_calls,
) -> None:
    """Send a critical notification when PM2.5 exceeds 40 for 20 seconds."""

    assert await async_setup_component(hass, "automation", pm25_alert_config)

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_pm2_5", "10")
    await hass.async_block_till_done()

    # Transition to high PM2.5 level
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_pm2_5", "45")
    await asyncio.sleep(0.05)

    # Before the 20-second duration elapses, no notification should be sent
    assert len(notify_service_calls) == 0

    # The action waits for 20 uninterrupted seconds above the threshold.
    future = dt_util.utcnow() + timedelta(seconds=21)
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    assert len(notify_service_calls) == 1
    call = notify_service_calls[0]
    assert call.domain == "notify"
    assert "PM2.5 is high" in call.data.get("message", "")
    assert call.data.get("data", {}).get("push", {}).get("sound", {}).get("critical") == 1


async def test_pm25_alert_blocked_when_automations_disabled(
    hass,
    pm25_alert_config,
    notify_service_calls,
) -> None:
    """Do not send PM2.5 alert when automations_enabled is off."""

    assert await async_setup_component(hass, "automation", pm25_alert_config)

    hass.states.async_set("input_boolean.automations_enabled", "off")
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_pm2_5", "10")
    await hass.async_block_till_done()

    hass.states.async_set("sensor.alpstuga_air_quality_monitor_pm2_5", "50")
    await hass.async_block_till_done()

    future = dt_util.utcnow() + timedelta(seconds=25)
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    assert len(notify_service_calls) == 0


@pytest.mark.parametrize("suffix,high,seconds", [("pm2_5", 45, 20), ("carbon_dioxide", 1200, 60)])
@pytest.mark.parametrize("case", ["loaded", "enabled", "appeared", "cleared"])
async def test_high_reading_recovery(
    hass, pm25_alert_config, co2_alert_config, notify_service_calls, suffix, high, seconds, case
):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    hass.states.async_set(master, "off" if case == "enabled" else "on")
    if case != "appeared":
        hass.states.async_set(sensor, str(high))
    assert await async_setup_component(hass, "automation", config)
    hass.bus.async_fire("automation_reloaded")
    await asyncio.sleep(0.05)
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(high + 1))
    await asyncio.sleep(0.05)
    assert not notify_service_calls
    if case == "cleared":
        hass.states.async_set(sensor, "0")
        await asyncio.sleep(0.05)
    for elapsed in (seconds + 1, seconds * 3):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=elapsed))
        await hass.async_block_till_done()
    assert len(notify_service_calls) == (0 if case == "cleared" else 1)


async def test_co2_alert_triggers_notification_when_above_threshold(
    hass,
    co2_alert_config,
    notify_service_calls,
) -> None:
    """Send a critical notification when CO2 exceeds 1000 for 1 minute."""

    assert await async_setup_component(hass, "automation", co2_alert_config)

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_carbon_dioxide", "600")
    await hass.async_block_till_done()

    # Transition to high CO2 level
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_carbon_dioxide", "1200")
    await asyncio.sleep(0.05)

    assert len(notify_service_calls) == 0

    # The action waits for 60 uninterrupted seconds above the threshold.
    future = dt_util.utcnow() + timedelta(seconds=61)
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    assert len(notify_service_calls) == 1
    call = notify_service_calls[0]
    assert call.domain == "notify"
    assert "CO2 is high" in call.data.get("message", "")
    assert call.data.get("data", {}).get("push", {}).get("sound", {}).get("critical") == 1


async def test_co2_alert_blocked_when_automations_disabled(
    hass,
    co2_alert_config,
    notify_service_calls,
) -> None:
    """Do not send CO2 alert when automations_enabled is off."""

    assert await async_setup_component(hass, "automation", co2_alert_config)

    hass.states.async_set("input_boolean.automations_enabled", "off")
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_carbon_dioxide", "600")
    await hass.async_block_till_done()

    hass.states.async_set("sensor.alpstuga_air_quality_monitor_carbon_dioxide", "1200")
    await hass.async_block_till_done()

    future = dt_util.utcnow() + timedelta(seconds=65)
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    async_fire_time_changed(hass, future)
    await hass.async_block_till_done()

    assert len(notify_service_calls) == 0


@pytest.mark.parametrize("suffix,high,seconds", [("pm2_5", 45, 20), ("carbon_dioxide", 1200, 60)])
async def test_already_high_before_start(
    hass, pm25_alert_config, co2_alert_config, notify_service_calls, suffix, high, seconds
):
    from homeassistant.core import CoreState
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    hass.set_state(CoreState.not_running)
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_" + suffix, str(high))
    assert await async_setup_component(hass, "automation", config)
    await hass.async_start()
    await asyncio.sleep(0.05)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds - 2))
    await asyncio.sleep(0.05)
    assert not notify_service_calls
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds + 1))
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)
    assert len(notify_service_calls) == 1


@pytest.mark.parametrize("interruption", ["unknown", "unavailable", "disabled", "40"])
async def test_alert_requires_uninterrupted_high(
    hass, pm25_alert_config, notify_service_calls, interruption
):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    master = "input_boolean.automations_enabled"
    sensor = "sensor.alpstuga_air_quality_monitor_pm2_5"
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, "30")
    assert await async_setup_component(hass, "automation", pm25_alert_config)
    hass.states.async_set(sensor, "50")
    await asyncio.sleep(0.05)
    if interruption == "disabled":
        hass.states.async_set(master, "off")
    else:
        hass.states.async_set(sensor, interruption)
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=21))
    await hass.async_block_till_done()
    assert not notify_service_calls

    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, "60")
    await asyncio.sleep(0.05)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=18))
    await asyncio.sleep(0.05)
    assert not notify_service_calls
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=21))
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)
    assert len(notify_service_calls) == 1
    hass.states.async_set(sensor, "55")
    await asyncio.sleep(0.05)
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=25))
    await asyncio.wait_for(hass.async_block_till_done(), timeout=2)
    assert len(notify_service_calls) == 1


async def reload_alert(hass, config, revision):
    """Use HA's actual service; substitute only the synthetic configuration source."""
    replacement = deepcopy(config)
    replacement["automation"][0]["description"] = revision
    with patch("homeassistant.config.async_hass_config_yaml", return_value=replacement):
        await hass.services.async_call("automation", "reload", blocking=True)


@pytest.mark.parametrize("suffix,high,seconds", [("pm2_5", 45, 20), ("carbon_dioxide", 1200, 60)])
@pytest.mark.parametrize("case", ["pending_reload", "actual_reload", "new_excursion"])
async def test_alert_deadline(
    hass, pm25_alert_config, co2_alert_config, notify_service_calls, freezer,
    suffix, high, seconds, case
):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async def advance(elapsed):
        freezer.tick(timedelta(seconds=elapsed))
        async_fire_time_changed(hass, dt_util.utcnow())
        # Freezer also holds the asyncio clock; yield without a wall-clock timeout.
        for _ in range(30):
            await asyncio.sleep(0)

    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, "30")
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(high))
    await advance(0)
    await advance(seconds // 2)
    if case == "pending_reload":
        hass.bus.async_fire("automation_reloaded")
    elif case == "actual_reload":
        await reload_alert(hass, config, "Force replacement on reload")
    else:
        hass.states.async_set(sensor, "30")
        await asyncio.sleep(0)
        hass.states.async_set(sensor, str(high))
    await advance(0)
    await advance(seconds // 2 - 1)
    assert not notify_service_calls
    await advance(2)
    first_deadline = len(notify_service_calls)
    await advance(seconds)
    assert first_deadline == (0 if case == "new_excursion" else 1)
    assert len(notify_service_calls) == 1


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
@pytest.mark.parametrize("reset", ["normal", "unknown", "unavailable", "master"])
async def test_alert_episode(hass, pm25_alert_config, co2_alert_config, notify_service_calls,
                             freezer, suffix, limit, seconds, reset):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async def advance(seconds=0):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass, dt_util.utcnow())
        for _ in range(40):
            await asyncio.sleep(0)

    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance()
    await advance(seconds + 1)
    assert len(notify_service_calls) == 1
    for i in range(2):
        hass.states.async_set(sensor, str(limit + 2 + i))
        hass.bus.async_fire("automation_reloaded")
        await advance()
        await advance(seconds + 1)
        assert len(notify_service_calls) == 1
    if reset == "master":
        hass.states.async_set(master, "off")
    else:
        hass.states.async_set(sensor, str(limit) if reset == "normal" else reset)
    await advance(1)
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit + 4))
    await advance()
    await advance(seconds - 1)
    assert len(notify_service_calls) == 1
    await advance(2)
    assert len(notify_service_calls) == 2


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
async def test_failed_notify_retries_on_reload(hass, pm25_alert_config, co2_alert_config,
                                             notify_service_calls, suffix, limit, seconds):
    from homeassistant.exceptions import HomeAssistantError
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    service = next(a["action"].split(".")[1] for a in config["automation"][0]["actions"]
                   if a.get("action", "").startswith("notify."))
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"

    async def notify(call):
        notify_service_calls.append(call)
        if len(notify_service_calls) == 1:
            raise HomeAssistantError("simulated delivery failure")

    async def wait():
        await asyncio.sleep(0.05)
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds + 1))
        await asyncio.wait_for(hass.async_block_till_done(), timeout=2)

    hass.services.async_register("notify", service, notify)
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await wait()
    assert len(notify_service_calls) == 1
    assert hass.states.is_state(marker, "")
    hass.bus.async_fire("automation_reloaded")
    await wait()
    assert len(notify_service_calls) == 2
    assert hass.states.get(marker).state
    entity = hass.states.async_entity_ids("automation")[0]
    await hass.services.async_call("automation", "turn_off", {"entity_id": entity}, blocking=True)
    hass.states.async_set(sensor, str(limit))
    await hass.async_block_till_done()
    hass.states.async_set(sensor, str(limit + 2))
    await hass.async_block_till_done()
    await hass.services.async_call("automation", "turn_on", {"entity_id": entity}, blocking=True)
    hass.bus.async_fire("automation_reloaded")
    await wait()
    assert len(notify_service_calls) == 3



@pytest.mark.parametrize("suffix,high,seconds", [("pm2_5", 45, 20), ("carbon_dioxide", 1200, 60)])
async def test_reload_notifies_overdue_episode_once(
    hass, pm25_alert_config, co2_alert_config, notify_service_calls, freezer,
    suffix, high, seconds,
):
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("sensor.alpstuga_air_quality_monitor_" + suffix, str(high))
    # Already high when the automation is set up: no new high edge or HA startup.
    await hass.async_block_till_done()
    assert await async_setup_component(hass, "automation", config)
    freezer.tick(timedelta(seconds=seconds + 1))
    assert not notify_service_calls

    await reload_alert(hass, config, "First replacement")
    for _ in range(50):
        await asyncio.sleep(0)
    assert len(notify_service_calls) == 1
    await reload_alert(hass, config, "Second replacement")
    for _ in range(50):
        await asyncio.sleep(0)
    assert len(notify_service_calls) == 1
