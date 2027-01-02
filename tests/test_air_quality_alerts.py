from __future__ import annotations

import asyncio
import json
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util


def push_service(configuration_yaml):
    sequence = configuration_yaml["script air_quality_helpers"]["air_quality_critical_push"]["sequence"]
    return next(step["action"].split(".", 1)[1] for step in sequence if step.get("action", "").startswith("notify."))


@pytest.fixture(autouse=True)
async def alert_helpers(hass, configuration_yaml):
    for domain in ("input_text", "template"):
        assert await async_setup_component(hass, domain, {domain: configuration_yaml[domain]})
    assert await async_setup_component(hass, "persistent_notification", {})
    # Exercise native HA's extra script block merging, keeping the existing
    # script: !include scripts.yaml configuration independent.
    fake_push_service = push_service(configuration_yaml)
    async def noop(_call):
        pass
    hass.services.async_register("notify", fake_push_service, noop)
    assert await async_setup_component(hass, "script", {
        "script": {"unrelated_existing_script": {"sequence": []}},
        "script air_quality_helpers": configuration_yaml["script air_quality_helpers"],
    })
    assert hass.services.has_service("script", "air_quality_critical_push")
    assert hass.services.has_service("script", "unrelated_existing_script")
    await hass.async_block_till_done()


@pytest.fixture
def notify_service_calls(hass, configuration_yaml):
    calls = []
    service = push_service(configuration_yaml)

    async def notify(call):
        calls.append(call)

    hass.services.async_register("notify", service, notify)
    return calls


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
@pytest.mark.parametrize("failures", [0, 1, 3])
@pytest.mark.parametrize("reload_kind", ["none", "automation"])
async def test_explicit_failure_bounded_retry(
    hass, pm25_alert_config, co2_alert_config, notify_service_calls, configuration_yaml,
    freezer, suffix, limit, seconds, failures, reload_kind
):
    from homeassistant.exceptions import HomeAssistantError
    service = push_service(configuration_yaml)
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    local_calls = []
    original_create = hass.services.async_services()["persistent_notification"]["create"]
    async def local_notice(call):
        local_calls.append(call)
        original_create.job.target(call)
    # Only intercept the in-process HA notification service: no mobile device.
    hass.services.async_register("persistent_notification", "create", local_notice)

    async def notify(call):
        notify_service_calls.append(call)
        if len(notify_service_calls) <= failures:
            raise HomeAssistantError("simulated surfaced notify failure")

    hass.services.async_register("notify", service, notify)
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    first = json.loads(hass.states.get(marker).state)
    assert first["phase"] == ("accepted" if failures == 0 else "failed")
    assert len(local_calls) == 1
    # Healthy high-to-higher updates cannot restart/extend the episode.
    hass.states.async_set(sensor, str(limit + 30))
    await advance(freezer, hass, 10)
    if reload_kind == "automation":
        await reload_alert(hass, config, "Retry in progress")
    await advance(freezer, hass, 19)
    assert len(notify_service_calls) == 1
    await advance(freezer, hass, 2)
    assert len(notify_service_calls) == (2 if failures else 1)
    await advance(freezer, hass, 61)
    assert len(notify_service_calls) == (3 if failures == 3 else 2 if failures else 1)
    await advance(freezer, hass, 3600)
    assert len(notify_service_calls) == (3 if failures == 3 else 2 if failures else 1)
    await reload_alert(hass, config, "After terminal result")
    await advance(freezer, hass, 3600)
    assert len(local_calls) == 1
    final = json.loads(hass.states.get(marker).state)
    assert final["phase"] == ("exhausted" if failures == 3 else "accepted")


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

async def advance(freezer, hass, seconds):
    from pytest_homeassistant_custom_component.common import async_fire_time_changed
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(80):
        await asyncio.sleep(0)


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
@pytest.mark.parametrize("stage", ["pending", "accepted"])
async def test_actual_template_reload_preserves_episode_and_deadline(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds, stage
):
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 5))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds // 2 if stage == "pending" else seconds + 1)
    before = json.loads(hass.states.get(marker).state)
    hass.states.async_set(sensor, str(limit + 10))
    await advance(freezer, hass, 0)
    assert json.loads(hass.states.get(marker).state) == before
    with patch("homeassistant.config.async_hass_config_yaml",
               return_value={"template": configuration_yaml["template"]}):
        await hass.services.async_call("template", "reload", blocking=True)
    await advance(freezer, hass, 0)
    assert json.loads(hass.states.get(marker).state) == before
    assert len(notify_service_calls) == (0 if stage == "pending" else 1)
    if stage == "pending":
        await advance(freezer, hass, seconds // 2 - 1)
        assert not notify_service_calls
        await advance(freezer, hass, 2)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    hass.states.async_set(sensor, str(limit))
    await advance(freezer, hass, 1)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 2

@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
@pytest.mark.parametrize("interruption", ["master", "unknown", "unavailable", "normal"])
async def test_retry_abandoned_on_interruption_then_full_new_debounce(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds, interruption
):
    from homeassistant.exceptions import HomeAssistantError
    service = push_service(configuration_yaml)
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"

    async def notify(call):
        notify_service_calls.append(call)
        if len(notify_service_calls) == 1:
            raise HomeAssistantError("synthetic first request rejected")

    hass.services.async_register("notify", service, notify)
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    first = json.loads(hass.states.get(marker).state)
    await advance(freezer, hass, 10)
    if interruption == "master":
        hass.states.async_set(master, "off")
    else:
        hass.states.async_set(sensor, str(limit) if interruption == "normal" else interruption)
    await advance(freezer, hass, 0)
    await advance(freezer, hass, 120)
    assert len(notify_service_calls) == 1
    assert hass.states.get(marker).state == ""
    if interruption == "master":
        hass.states.async_set(master, "on")
    else:
        hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    assert json.loads(hass.states.get(marker).state)["id"] != first["id"]
    await advance(freezer, hass, seconds - 1)
    assert len(notify_service_calls) == 1
    await advance(freezer, hass, 2)
    assert len(notify_service_calls) == 2


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
async def test_reload_during_ambiguous_in_flight_attempt_does_not_resend(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds
):
    service = push_service(configuration_yaml)
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    release = asyncio.Event()

    async def notify(call):
        notify_service_calls.append(call)
        await release.wait()

    hass.services.async_register("notify", service, notify)
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    assert json.loads(hass.states.get(marker).state)["phase"] == "in_flight"
    reload_task = asyncio.create_task(reload_alert(hass, config, "Inflight replacement"))
    await advance(freezer, hass, 0)
    release.set()
    await reload_task
    await advance(freezer, hass, 0)
    await advance(freezer, hass, 3600)
    assert len(notify_service_calls) == 1
    assert json.loads(hass.states.get(marker).state)["phase"] in ["accepted", "in_flight"]

@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
async def test_actual_helper_reload_preserves_pending_episode(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds
):
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 10))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds // 2)
    before = hass.states.get(marker).state
    with patch("homeassistant.config.async_hass_config_yaml",
               return_value={"input_text": configuration_yaml["input_text"]}):
        await hass.services.async_call("input_text", "reload", blocking=True)
    await advance(freezer, hass, 0)
    assert hass.states.get(marker).state == before
    await advance(freezer, hass, seconds // 2 - 1)
    assert not notify_service_calls
    await advance(freezer, hass, 2)
    assert len(notify_service_calls) == 1


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
async def test_actual_script_reload_of_inflight_request_does_not_resend(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds
):
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    release = asyncio.Event()
    async def notify(call):
        notify_service_calls.append(call)
        await release.wait()
    hass.services.async_register("notify", push_service(configuration_yaml), notify)
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    assert json.loads(hass.states.get(marker).state)["phase"] == "in_flight"
    scripts = deepcopy(configuration_yaml["script air_quality_helpers"])
    scripts["air_quality_critical_push"]["description"] = "Replacement during pending call"
    with patch("homeassistant.config.async_hass_config_yaml",
               return_value={"script": {}, "script air_quality_helpers": scripts}):
        reload_task = asyncio.create_task(hass.services.async_call("script", "reload", blocking=True))
        await advance(freezer, hass, 0)
        release.set()
        await reload_task
    await advance(freezer, hass, 0)
    await advance(freezer, hass, 3600)
    assert len(notify_service_calls) == 1
    assert json.loads(hass.states.get(marker).state)["phase"] in ["accepted", "in_flight"]

@pytest.mark.parametrize("automation_id,marker,sensor,limit,seconds", [
    ("1770454261000", "input_text.pm25_notified_episode", "sensor.alpstuga_air_quality_monitor_pm2_5", 40, 20),
    ("1770455525782", "input_text.co2_notified_episode", "sensor.alpstuga_air_quality_monitor_carbon_dioxide", 1000, 60),
])
async def test_disabled_controller_clears_progress_without_either_notification(
    hass, automations_yaml, notify_service_calls, freezer, automation_id, marker, sensor, limit, seconds
):
    from homeassistant.const import EVENT_CALL_SERVICE
    local_calls = []
    def observe(event):
        if event.data["domain"] == "persistent_notification" and event.data["service"] == "create":
            local_calls.append(event)
    hass.bus.async_listen(EVENT_CALL_SERVICE, observe)
    master = "input_boolean.automations_enabled"
    config = {"automation": [next(a for a in automations_yaml if a["id"] == automation_id)]}
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    assert json.loads(hass.states.get(marker).state)["phase"] == "pending"
    await advance(freezer, hass, seconds // 2)
    hass.states.async_set(master, "off")
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds * 2)
    assert hass.states.get(marker).state == ""
    assert not notify_service_calls and not local_calls
    # An explicitly called helper with otherwise matching synthetic marker
    # must also refuse output when the master switch is off.
    await hass.services.async_call("input_text", "set_value", {
        "entity_id": marker, "value": json.dumps({"id":"synthetic", "phase":"in_flight"})
    }, blocking=True)
    result = await hass.services.async_call("script", "air_quality_critical_push", {
        "sensor":sensor, "marker":marker, "limit":limit, "episode_id":"synthetic", "message":"synthetic"
    }, blocking=True, return_response=True)
    assert result == {}
    assert not notify_service_calls and not local_calls

@pytest.mark.parametrize("suffix,limit", [("pm2_5", 40), ("carbon_dioxide", 1000)])
async def test_trigger_witness_restored_on_template_reload(
    hass, configuration_yaml, freezer, suffix, limit
):
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    witness = "binary_sensor." + ("pm25" if suffix == "pm2_5" else "co2") + "_alert_active"
    master = "input_boolean.automations_enabled"
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    await advance(freezer, hass, 0)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 1)
    assert hass.states.is_state(witness, "on")
    token = hass.states.get(witness).attributes["episode"]
    assert token and "|" in token
    hass.states.async_set(sensor, str(limit + 10))
    await advance(freezer, hass, 0)
    assert hass.states.get(witness).attributes["episode"] == token
    await advance(freezer, hass, 10)
    # Real template.reload recreates the witness using HA RestoreEntity.
    with patch("homeassistant.config.async_hass_config_yaml",
               return_value={"template": configuration_yaml["template"]}):
        await hass.services.async_call("template", "reload", blocking=True)
    await advance(freezer, hass, 0)
    assert hass.states.is_state(witness, "on")
    assert hass.states.get(witness).attributes["episode"] == token
    hass.states.async_set(sensor, str(limit))
    await advance(freezer, hass, 0)
    assert hass.states.is_state(witness, "off")
    hass.states.async_set(sensor, str(limit + 10))
    await advance(freezer, hass, 0)
    assert hass.states.is_state(witness, "on")
    assert hass.states.get(witness).attributes["episode"] != token


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
@pytest.mark.parametrize("edge", ["sensor", "master"])
async def test_gap_after_accepted_episode(
    hass, pm25_alert_config, co2_alert_config, notify_service_calls, freezer, suffix, limit, seconds, edge
):
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    entity = hass.states.async_entity_ids("automation")[0]
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    old = json.loads(hass.states.get(marker).state)
    await hass.services.async_call("automation", "turn_off", {"entity_id": entity}, blocking=True)
    if edge == "master":
        hass.states.async_set(master, "off")
        await advance(freezer, hass, 5)
        hass.states.async_set(master, "on")
    else:
        hass.states.async_set(sensor, str(limit))
        await advance(freezer, hass, 5)
        hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 1)
    await hass.services.async_call("automation", "turn_on", {"entity_id": entity}, blocking=True)
    hass.bus.async_fire("automation_reloaded")
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 2, (edge, old, hass.states.get(marker).state)


@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
@pytest.mark.parametrize("scenario", ["no_crossing", "crossing_higher", "crossing_after_template_reload", "master_after_template_reload", "rapid_crossing_detached"])
async def test_actual_automation_reload_gap(hass, configuration_yaml, pm25_alert_config, co2_alert_config, notify_service_calls, freezer, suffix, limit, seconds, scenario):
    from homeassistant.components.automation import AutomationEntity
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    previous = json.loads(hass.states.get(marker).state)
    original_remove = AutomationEntity.async_will_remove_from_hass
    did_inject = False
    async def remove_with_injected_events(self):
        nonlocal did_inject
        await original_remove(self)
        if did_inject:
            return
        did_inject = True
        if "template_reload" in scenario:
            with patch("homeassistant.config.async_hass_config_yaml", return_value={"template": configuration_yaml["template"]}):
                await hass.services.async_call("template", "reload", blocking=True)
            await advance(freezer, hass, 1)
        if scenario == "no_crossing":
            hass.states.async_set(sensor, str(limit + 2))
            await advance(freezer, hass, 1)
        elif scenario == "master_after_template_reload":
            hass.states.async_set(master, "off")
            await advance(freezer, hass, 1)
            hass.states.async_set(master, "on")
            await advance(freezer, hass, 1)
        else:
            hass.states.async_set(sensor, str(limit))
            if scenario != "rapid_crossing_detached":
                await advance(freezer, hass, 1)
            hass.states.async_set(sensor, str(limit + 2))
            await advance(freezer, hass, 1)
            hass.states.async_set(sensor, str(limit + 3))
            await advance(freezer, hass, 1)
    with patch.object(AutomationEntity, "async_will_remove_from_hass", remove_with_injected_events):
        await reload_alert(hass, config, "Reviewer forcing actual automation replacement")
    assert did_inject
    await advance(freezer, hass, 0)
    assert len(notify_service_calls) == 1
    await advance(freezer, hass, seconds + 1)
    actual = json.loads(hass.states.get(marker).state)
    if scenario == "no_crossing":
        assert len(notify_service_calls) == 1 and actual["id"] == previous["id"]
    else:
        assert len(notify_service_calls) == 2 and actual["id"] != previous["id"], (scenario,previous,actual)

@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
async def test_missing_template_restore_cannot_replay_accepted_episode(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds
):
    from unittest.mock import AsyncMock
    from homeassistant.components.template.binary_sensor import TriggerBinarySensorEntity
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 5))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    previous = json.loads(hass.states.get(marker).state)
    with patch.object(TriggerBinarySensorEntity, "async_get_last_state", new=AsyncMock(return_value=None)), patch(
        "homeassistant.config.async_hass_config_yaml", return_value={"template": configuration_yaml["template"]}
    ):
        await hass.services.async_call("template", "reload", blocking=True)
    await advance(freezer, hass, seconds + 1)
    hass.states.async_set(sensor, str(limit + 10))
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    assert json.loads(hass.states.get(marker).state)["id"] == previous["id"]

@pytest.mark.parametrize("suffix,limit,seconds", [("pm2_5", 40, 20), ("carbon_dioxide", 1000, 60)])
@pytest.mark.parametrize("edge", ["raw", "master"])
@pytest.mark.parametrize("rapid", [False, True])
async def test_witness_reload_gap_with_observed_falling_edge_requires_fresh_debounce(
    hass, configuration_yaml, pm25_alert_config, co2_alert_config,
    notify_service_calls, freezer, suffix, limit, seconds, edge, rapid
):
    """Controller sees a genuine break while the template witness is detached."""
    from homeassistant.components import template
    sensor = "sensor.alpstuga_air_quality_monitor_" + suffix
    master = "input_boolean.automations_enabled"
    marker = "input_text." + ("pm25" if suffix == "pm2_5" else "co2") + "_notified_episode"
    config = pm25_alert_config if suffix == "pm2_5" else co2_alert_config
    hass.states.async_set(master, "on")
    hass.states.async_set(sensor, str(limit))
    assert await async_setup_component(hass, "automation", config)
    hass.states.async_set(sensor, str(limit + 1))
    await advance(freezer, hass, 0)
    await advance(freezer, hass, seconds + 1)
    assert len(notify_service_calls) == 1
    previous = json.loads(hass.states.get(marker).state)
    old_process = template._process_config

    async def process_with_gap(hass_arg, config_arg):
        hass.states.async_set(master if edge == "master" else sensor,
                              "off" if edge == "master" else str(limit))
        if not rapid:
            await advance(freezer, hass, 1)
            assert hass.states.get(marker).state == ""
        hass.states.async_set(master if edge == "master" else sensor,
                              "on" if edge == "master" else str(limit + 2))
        await advance(freezer, hass, 1)
        assert hass.states.get(marker).state == ""
        await old_process(hass_arg, config_arg)

    with patch("homeassistant.config.async_hass_config_yaml",
               return_value={"template": configuration_yaml["template"]}), patch.object(
        template, "_process_config", process_with_gap
    ):
        await hass.services.async_call("template", "reload", blocking=True)
    await advance(freezer, hass, 0)
    assert len(notify_service_calls) == 1
    await advance(freezer, hass, seconds - 3)
    assert len(notify_service_calls) == 1
    await advance(freezer, hass, 4)
    assert len(notify_service_calls) == 2
    assert json.loads(hass.states.get(marker).state)["id"] != previous["id"]
