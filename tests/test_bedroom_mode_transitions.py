"""F01/F02, baseline a0dd08d. Synthetic states only.

Wake error/cancel left Sleep locked. Focus exit with the master disabled
left Focus locked. Focus or Sleep during wake replaced saved on with off.
"""

import asyncio

import pytest
from homeassistant.core import Context, CoreState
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
async def test_only_confirmed_manual_last_light_disables_auto_on(hass, bedroom, light, user_id):
    await bedroom("on")
    hass.states.async_set(light, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "on")
    hass.states.async_set(light, "off", context=Context(user_id=user_id))
    await settle_light_events(hass)
    assert hass.states.is_state(AUTO, "off" if user_id else "on")


async def fail_flash(call):
    raise HomeAssistantError("simulated wake failure")


@pytest.mark.parametrize("mode", [FOCUS, SLEEP])
@pytest.mark.parametrize("original,stale", [("on", "off"), ("off", "on")])
@pytest.mark.parametrize("invalid", ["unknown", "unavailable"])
async def test_b03_skip_unreadable_entry(
    hass, bedroom, light_service_calls, mode, original, stale, invalid, automations_yaml
):
    # Ordinary motion is blocked, but Sleep has its own independent night light.
    automations_yaml[:] = [a for a in automations_yaml if a["id"] != "1773030487845"]
    await bedroom(original)
    await change(hass, SAVED, stale)
    hass.states.async_set(AUTO, invalid)
    await change(hass, mode, "on")
    await asyncio.sleep(0.1)
    assert hass.states.is_state(mode, "on")
    assert hass.states.is_state(SLEEP_LOCK, "off")
    assert hass.states.is_state(FOCUS_LOCK, "off")
    assert hass.states.is_state(AUTO, invalid)
    hass.states.async_set(AUTO, original)
    await change(hass, MASTER, "off")
    await change(hass, MASTER, "on")
    hass.bus.async_fire("automation_reloaded")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    hass.states.async_set("binary_sensor.myggspray_wrlss_mtn_sensor_occupancy", "on")
    await settle_light_events(hass)
    await change(hass, mode, "off")
    await settle_light_events(hass)
    assert not light_service_calls
    assert hass.states.is_state(AUTO, original)
    assert hass.states.is_state(SAVED, stale)


@pytest.mark.parametrize("mode", [FOCUS, SLEEP])
async def test_b03_snapshot_write_lost(hass, bedroom, light_service_calls, mode):
    await bedroom("on")
    await change(hass, SAVED, "off")
    async def ignore_snapshot(call):
        for entity in call.data["entity_id"]:
            if entity != SAVED:
                hass.states.async_set(entity, "on", context=call.context)

    hass.services.async_register("input_boolean", "turn_on", ignore_snapshot)
    hass.states.async_set(mode, "on")
    await asyncio.sleep(0.1)
    assert hass.states.is_state(SLEEP_LOCK, "off")
    assert hass.states.is_state(FOCUS_LOCK, "off")
    assert hass.states.is_state(AUTO, "on")
    assert not light_service_calls


@pytest.mark.parametrize("mode,lock", [(FOCUS, FOCUS_LOCK), (SLEEP, SLEEP_LOCK)])
async def test_b03_exit_waits_for_auto(hass, bedroom, light_service_calls, mode, lock):
    await bedroom("on", mode)
    hass.states.async_set(AUTO, "unavailable")
    await change(hass, mode, "off")
    await settle_light_events(hass)
    assert hass.states.is_state(AUTO, "unavailable")
    assert hass.states.is_state(lock, "on")
    light_service_calls.clear()
    await change(hass, MASTER, "off")
    hass.states.async_set(AUTO, "off")
    await settle_light_events(hass)
    assert hass.states.is_state(lock, "on")
    await change(hass, MASTER, "on")
    await settle_light_events(hass)
    assert_restored(hass, "on")
    assert not light_service_calls


@pytest.mark.parametrize("mode", [FOCUS, SLEEP])
async def test_b03_mode_reappearing_is_not_entry(hass, bedroom, light_service_calls, mode):
    await bedroom("on")
    hass.states.async_set(mode, "unavailable")
    hass.states.async_set(mode, "on")
    await asyncio.sleep(0.1)
    assert not light_service_calls
    assert_restored(hass, "on")


@pytest.mark.parametrize("mode", [FOCUS, SLEEP])
async def test_b03_owned_mode_recovers_off_without_scene(hass, bedroom, light_service_calls, mode):
    await bedroom("on", mode)
    hass.states.async_set(mode, "unavailable")
    await settle_light_events(hass)
    hass.states.async_set(mode, "off")
    await settle_light_events(hass)
    assert_restored(hass, "on")
    assert not light_service_calls


async def test_b03_lost_restore_does_not_release_lock(hass, bedroom):
    await bedroom("on", FOCUS)
    blocked = True

    async def restore(call):
        if not blocked:
            hass.states.async_set(AUTO, "on", context=call.context)

    hass.services.async_register("input_boolean", "turn_on", restore)
    await change(hass, FOCUS, "off")
    await settle_light_events(hass)
    assert hass.states.is_state(FOCUS_LOCK, "on")
    assert hass.states.is_state(AUTO, "off")
    blocked = False
    hass.bus.async_fire("automation_reloaded")
    await settle_light_events(hass)
    assert_restored(hass, "on")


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


@pytest.mark.parametrize("mode", [SLEEP, FOCUS, None])
@pytest.mark.parametrize("event", ["automation_reloaded", "startup"])
async def test_reconcile_after_load(hass, bedroom, light_service_calls, mode, event):
    if event == "startup":
        hass.set_state(CoreState.not_running)
    await bedroom("off", mode)
    if not mode:
        await change(hass, SLEEP_LOCK, "on")
    await change(hass, AUTO, "on")
    await hass.async_block_till_done()
    if event == "startup":
        await hass.async_start()
    else:
        hass.bus.async_fire(event)
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    assert hass.states.is_state(SAVED, "off")
    assert hass.states.is_state(SLEEP_LOCK, "on" if mode == SLEEP else "off")
    assert hass.states.is_state(FOCUS_LOCK, "on" if mode == FOCUS else "off")
    assert not light_service_calls


async def test_master_stops_wake(hass, bedroom, light_service_calls):
    await bedroom("on", SLEEP)
    await first_flash(hass, light_service_calls)
    await change(hass, MASTER, "off")
    await asyncio.sleep(1.2)
    assert len(light_service_calls) == 1
    await change(hass, MASTER, "on")
    await hass.async_block_till_done()
    assert_restored(hass, "on")


async def test_master_cycle_does_not_resume_stale_animation(hass, bedroom, light_service_calls):
    await bedroom("on", SLEEP)
    await first_flash(hass, light_service_calls)
    await change(hass, MASTER, "off")
    await change(hass, MASTER, "on")
    await hass.async_block_till_done()
    assert_restored(hass, "on")
    assert len(light_service_calls) == 1


@pytest.mark.parametrize("mode", [FOCUS, SLEEP])
async def test_exit_waits_for_known_saved_state(hass, bedroom, mode):
    await bedroom("on", mode)
    hass.states.async_set(SAVED, "unavailable")
    await change(hass, mode, "off")
    await hass.async_block_till_done()
    lock = FOCUS_LOCK if mode == FOCUS else SLEEP_LOCK
    assert hass.states.is_state(lock, "on")
    hass.states.async_set(SAVED, "on")
    await hass.async_block_till_done()
    assert_restored(hass, "on")


async def test_recovery_references_loaded_mode_entities(hass, bedroom, automations_yaml):
    await bedroom("on")
    recovery = next(a for a in automations_yaml if a["id"] == "1775000000005")
    watch = next(t for t in recovery["triggers"] if t.get("attribute") == "current")
    assert {hass.states.get(entity).attributes["id"] for entity in watch["entity_id"]} == {
        "1773033168449", "1773271583160"
    }
    for entity in watch["entity_id"]:
        assert f"state_attr('{entity}', 'current')" in recovery["conditions"][-1]["value_template"]


@pytest.mark.parametrize("saved", ["on", "off"])
async def test_disabled_focus_during_takeover(hass, bedroom, light_service_calls, saved):
    await bedroom(saved, SLEEP)
    target = {"entity_id": "automation.bedroom_focus_mode_sync"}
    await hass.services.async_call("automation", "turn_off", target, blocking=True)
    await first_flash(hass, light_service_calls)
    await change(hass, FOCUS, "on")
    await hass.async_block_till_done()
    await change(hass, FOCUS, "off")
    await hass.async_block_till_done()
    before = list(light_service_calls)
    await hass.services.async_call("automation", "turn_on", target, blocking=True)
    await hass.async_block_till_done()
    assert_restored(hass, saved)
    assert light_service_calls == before


async def test_vacancy_preserves_sleep_preference(hass, bedroom, light_service_calls):
    from datetime import timedelta
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await bedroom("off", SLEEP)
    hass.states.async_set("timer.bedroom_occupancy_hold", "idle")
    for entity in ("media_player.bedroom_sony_tv_remote", "switch.grillplats_plug",
                   "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy",
                   "binary_sensor.bedroom_occupancy"):
        hass.states.async_set(entity, "off")
    await hass.async_block_till_done()
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    assert hass.states.is_state(SAVED, "off")
    assert hass.states.is_state(SLEEP_LOCK, "on")


@pytest.mark.parametrize("preference,stale", [("on", "off"), ("off", "on")])
async def test_sleep_without_ownership_does_not_restore_stale_preference(
    hass, bedroom, light_service_calls, preference, stale
):
    await bedroom(preference)
    await change(hass, SAVED, stale)
    await change(hass, MASTER, "off")
    await change(hass, SLEEP, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(SLEEP_LOCK, "off")
    await change(hass, MASTER, "on")
    await hass.async_block_till_done()
    await change(hass, SLEEP, "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, preference)
    assert hass.states.is_state(SAVED, stale)
    assert hass.states.is_state(SLEEP_LOCK, "off")
    assert not light_service_calls


@pytest.mark.parametrize("mode,lock", [(SLEEP, SLEEP_LOCK), (FOCUS, FOCUS_LOCK)])
@pytest.mark.parametrize("blocked", [MASTER, SAVED])
async def test_active_mode_retries_deferred_recovery(
    hass, bedroom, light_service_calls, mode, lock, blocked
):
    await bedroom("on", mode)
    if blocked == MASTER:
        await change(hass, MASTER, "off")
    else:
        hass.states.async_set(SAVED, "unavailable")
    await change(hass, AUTO, "on")
    hass.bus.async_fire("automation_reloaded")
    await hass.async_block_till_done()
    if blocked == MASTER:
        assert hass.states.is_state(AUTO, "on")
        await change(hass, MASTER, "on")
    else:
        hass.states.async_set(SAVED, "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    assert hass.states.is_state(SAVED, "on")
    assert hass.states.is_state(lock, "on")
    assert not light_service_calls

@pytest.mark.parametrize("saved", ["on", "off"])
@pytest.mark.parametrize("mode,lock", [(SLEEP, SLEEP_LOCK), (FOCUS, FOCUS_LOCK)])
@pytest.mark.parametrize("invalid", ["unknown", "unavailable"])
async def test_override_lock_recovery_after_mode_exit(hass, bedroom, saved, mode, lock, invalid):
    await bedroom(saved, mode)
    hass.states.async_set(lock, invalid)
    await change(hass, mode, "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(AUTO, "off")
    hass.states.async_set(lock, "on")
    await hass.async_block_till_done()
    assert_restored(hass, saved)


@pytest.mark.parametrize("saved", ["on", "off"])
@pytest.mark.parametrize("invalid", ["unknown", "unavailable"])
async def test_master_invalid_recovery_after_mode_exit(hass, bedroom, saved, invalid):
    await bedroom(saved, FOCUS)
    hass.states.async_set(MASTER, invalid)
    await change(hass, FOCUS, "off")
    await hass.async_block_till_done()
    assert hass.states.is_state(FOCUS_LOCK, "on")
    hass.states.async_set(MASTER, "on")
    await hass.async_block_till_done()
    assert_restored(hass, saved)



@pytest.mark.parametrize("saved", ["on", "off"])
@pytest.mark.parametrize("lock", [SLEEP_LOCK, FOCUS_LOCK])
async def test_recovery_does_not_release_interrupted_override_when_master_turns_off(
    hass, bedroom, monkeypatch, saved, lock
):
    from homeassistant.components.input_boolean import InputBoolean

    await bedroom(saved)
    # Seed an orphaned lock; isolate the recovery run from normal mode exits.
    await change(hass, lock, "on")
    await change(hass, AUTO, "off" if saved == "on" else "on")
    await hass.async_block_till_done()
    assert hass.states.is_state(lock, "on")

    entered = asyncio.Event()
    release = asyncio.Event()
    method = "async_turn_" + saved
    original = getattr(InputBoolean, method)

    async def delayed_restore(self, **kwargs):
        if self.entity_id == AUTO and not entered.is_set():
            entered.set()
            await release.wait()
        await original(self, **kwargs)

    monkeypatch.setattr(InputBoolean, method, delayed_restore)
    try:
        hass.bus.async_fire("automation_reloaded")
        await asyncio.wait_for(entered.wait(), timeout=2)
        await change(hass, MASTER, "off")
    finally:
        release.set()
    await hass.async_block_till_done()
    assert hass.states.is_state(lock, "on")

    await change(hass, MASTER, "on")
    await hass.async_block_till_done()
    assert_restored(hass, saved)


@pytest.mark.freeze_time("2026-05-05 03:30:00-07:00")
@pytest.mark.parametrize("hold,window", [("on", "on"), ("off", "on"), ("unavailable", "off"), ("off", "unavailable"), ("off", "off")])
async def test_sleep_vacancy_does_not_override_manual_or_unproved_window_owner(
    hass, bedroom, light_service_calls, hold, window, freezer
):
    from datetime import timedelta
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    await bedroom("on", SLEEP)
    hass.states.async_set("input_boolean.bedroom_night_light_manual_hold", hold)
    hass.states.async_set("light.window_light", window)
    hass.states.async_set(GROUP, "on")
    hass.states.async_set("timer.bedroom_occupancy_hold", "idle")
    for entity in ("media_player.bedroom_sony_tv_remote", "switch.grillplats_plug",
                   "binary_sensor.myggspray_wrlss_mtn_sensor_occupancy",
                   "binary_sensor.bedroom_occupancy"):
        hass.states.async_set(entity, "off")
    await hass.async_block_till_done()
    for _ in range(30):
        await asyncio.sleep(0)
    assert hass.states.is_state("input_boolean.bedroom_vacancy_pending", "on")
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, dt_util.utcnow())
    for _ in range(40):
        await asyncio.sleep(0)
    assert hass.states.is_state("input_boolean.bedroom_vacancy_pending", "off")
    assert [c.service for c in light_service_calls] == (["turn_off"] if hold == window == "off" else [])
