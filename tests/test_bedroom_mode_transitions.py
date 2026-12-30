"""F01/F02, baseline a0dd08d. Synthetic states only.

Wake error/cancel left Sleep locked. Focus exit with the master disabled
left Focus locked. Focus or Sleep during wake replaced saved on with off.
"""

import asyncio

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.setup import async_setup_component


MASTER = "input_boolean.automations_enabled"
SLEEP = "input_boolean.sleeping_mode"
FOCUS = "input_boolean.focus_mode"
SLEEP_LOCK = "input_boolean.bedroom_sleep_override_active"
FOCUS_LOCK = "input_boolean.bedroom_focus_override_active"
AUTO = "input_boolean.bedroom_auto_on_enabled"
SAVED = "input_boolean.bedroom_auto_on_restore_state"
GROUP = "light.bedroom_lights"
DESK = "light.desk_light"


@pytest.fixture
async def bedroom(hass, configuration_yaml, automations_yaml, light_service_calls):
    async def start(saved, mode=None):
        flags = configuration_yaml["input_boolean"]
        for key, enabled in {
            MASTER: True, SLEEP: mode == SLEEP, FOCUS: mode == FOCUS,
            SLEEP_LOCK: mode == SLEEP, FOCUS_LOCK: mode == FOCUS,
            AUTO: mode is None and saved == "on", SAVED: saved == "on",
        }.items():
            flags[key.split(".")[1]]["initial"] = enabled
        assert await async_setup_component(hass, "input_boolean", {"input_boolean": flags})
        hass.states.async_set("binary_sensor.bedroom_occupancy", "on")
        hass.states.async_set(GROUP, "off")
        hass.states.async_set(DESK, "off")
        assert await async_setup_component(hass, "automation", {"automation": automations_yaml})
        await hass.async_block_till_done()

    return start


async def change(hass, entity, value):
    await hass.services.async_call(
        "input_boolean", "turn_" + value, {"entity_id": entity}, blocking=True
    )


async def first_flash(hass, calls):
    started = asyncio.Event()

    def observe(event):
        if hass.states.is_state(GROUP, "on"):
            started.set()

    remove = async_track_state_change_event(hass, [GROUP], observe)
    try:
        await change(hass, SLEEP, "off")
        await asyncio.wait_for(started.wait(), timeout=5)
    finally:
        remove()
    assert calls[0].data["brightness_pct"] == 15
    assert hass.states.is_state(SLEEP_LOCK, "on")


async def settle_light_events(hass):
    """B01: the desk-off listener can run after the first drain."""
    await hass.async_block_till_done()
    await asyncio.sleep(0)
    await hass.async_block_till_done()


async def test_focus_cleanup_preserves_auto_on(hass, bedroom):
    await bedroom("on")
    await change(hass, FOCUS, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(DESK, "on")
    assert hass.states.is_state(AUTO, "off")
    await change(hass, FOCUS, "off")
    await settle_light_events(hass)
    assert hass.states.is_state(DESK, "off")
    assert_restored(hass, "on")


@pytest.mark.parametrize("light", [DESK, "light.bed_light"])
@pytest.mark.parametrize("user_id", [None, "test-user"])
async def test_manual_last_light_still_disables_auto_on(hass, bedroom, light, user_id):
    await bedroom("on")
    hass.states.async_set(light, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    hass.states.async_set(light, "off", context=Context(user_id=user_id))
    await settle_light_events(hass)
    assert hass.states.is_state(AUTO, "off")


async def fail_flash(call):
    raise HomeAssistantError("simulated wake failure")


def assert_restored(hass, saved):
    assert hass.states.is_state(SLEEP_LOCK, "off")
    assert hass.states.is_state(FOCUS_LOCK, "off")
    assert hass.states.is_state(AUTO, saved)
    assert hass.states.is_state(SAVED, saved)


def assert_focus(hass, calls):
    assert [(c.service, c.data["entity_id"], c.data.get("brightness_pct")) for c in calls] == [
        ("turn_off", [GROUP], None), ("turn_on", [DESK], 80),
    ]
    assert hass.states.is_state(DESK, "on")
    assert hass.states.is_state(FOCUS_LOCK, "on")
    assert hass.states.is_state(SLEEP_LOCK, "off")
    assert hass.states.is_state(AUTO, "off")


@pytest.mark.parametrize("saved", ["on", "off"])
@pytest.mark.parametrize("case", ["error", "cancel"])
async def test_wake_interruption(hass, bedroom, light_service_calls, saved, case, caplog):
    await bedroom(saved, SLEEP)
    if case == "error":
        hass.services.async_register("light", "turn_on", fail_flash)
        await change(hass, SLEEP, "off")
    else:
        await first_flash(hass, light_service_calls)
        target = {"entity_id": "automation.state_sync_sleep_mode_lighting"}
        for action in ("turn_off", "turn_on"):
            await hass.services.async_call("automation", action, target, blocking=True)
    await hass.async_block_till_done()
    if case == "error":
        assert "simulated wake failure" in caplog.text
    assert_restored(hass, saved)


@pytest.mark.parametrize("saved", ["on", "off"])
async def test_master_recovery(hass, bedroom, saved):
    await bedroom(saved, FOCUS)
    await change(hass, MASTER, "off")
    await change(hass, FOCUS, "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(FOCUS_LOCK, "on")
    await change(hass, MASTER, "on")
    await hass.async_block_till_done()
    assert_restored(hass, saved)


@pytest.mark.parametrize("saved", ["on", "off"])
@pytest.mark.parametrize("mode", [FOCUS, SLEEP])
async def test_takeover_during_wake(hass, bedroom, light_service_calls, saved, mode):
    await bedroom(saved, SLEEP)
    await first_flash(hass, light_service_calls)
    light_service_calls.clear()
    await change(hass, mode, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(SAVED, saved)
    assert hass.states.is_state(AUTO, "off")
    if mode == FOCUS:
        assert_focus(hass, light_service_calls)
    else:
        assert hass.states.is_state(SLEEP_LOCK, "on")
    await change(hass, mode, "off")
    await settle_light_events(hass)
    assert_restored(hass, saved)


@pytest.mark.parametrize("saved", ["on", "off"])
async def test_focus_to_sleep(hass, bedroom, saved):
    """R01: Focus released its lock before Sleep saved the temporary off."""
    await bedroom(saved)
    await change(hass, FOCUS, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(FOCUS_LOCK, "on")
    assert hass.states.is_state(SAVED, saved)
    await asyncio.gather(change(hass, FOCUS, "off"), change(hass, SLEEP, "on"))
    await hass.async_block_till_done()
    assert hass.states.is_state(SAVED, saved)
    assert hass.states.is_state(SLEEP_LOCK, "on")
    assert hass.states.is_state(FOCUS_LOCK, "off")
    await change(hass, SLEEP, "off")
    await hass.async_block_till_done()
    assert_restored(hass, saved)


@pytest.mark.parametrize("focus_first", [True, False])
async def test_simultaneous_wake_and_focus(hass, bedroom, light_service_calls, focus_first):
    """R02: stale wake commands followed the 80% desk command."""
    await bedroom("on", SLEEP)
    changes = [change(hass, FOCUS, "on"), change(hass, SLEEP, "off")]
    await asyncio.gather(*(changes if focus_first else changes[::-1]))
    await hass.async_block_till_done()
    assert_focus(hass, light_service_calls)
    await change(hass, FOCUS, "off")
    await settle_light_events(hass)
    assert_restored(hass, "on")


@pytest.mark.parametrize("mode", [SLEEP, FOCUS])
@pytest.mark.parametrize("invalid", ["unknown", "unavailable"])
async def test_invalid_preference(hass, bedroom, caplog, mode, invalid):
    """R03: invalid helper values became nonexistent service names."""
    await bedroom("on")
    hass.states.async_set(AUTO, invalid)
    await change(hass, mode, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(SAVED, "on")
    assert f"input_boolean.turn_{invalid}" not in caplog.text


@pytest.mark.parametrize("saved", ["on", "off"])
async def test_retry_restore(hass, bedroom, saved, caplog):
    """R05: recovery never retried after the saved preference became valid."""
    await bedroom(saved, SLEEP)
    hass.states.async_set(SAVED, "unavailable")
    hass.services.async_register("light", "turn_on", fail_flash)
    await change(hass, SLEEP, "off")
    await hass.async_block_till_done()
    assert "simulated wake failure" in caplog.text
    assert hass.states.is_state(SLEEP_LOCK, "on")
    hass.states.async_set(SAVED, saved)
    await hass.async_block_till_done()
    assert_restored(hass, saved)
