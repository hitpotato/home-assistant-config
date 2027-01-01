from __future__ import annotations

from homeassistant.setup import async_setup_component


async def test_focus_start_records_on_state_and_disables_main_al(
    hass,
    focus_mode_lighting_config,
    switch_service_calls,
    input_boolean_service_calls,
    light_service_calls,
) -> None:
    """Focus entry should save AL ownership before it applies a custom desk-light scene."""

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "off")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_restore_state", "off")
    hass.states.async_set("input_boolean.bedroom_sleep_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_focus_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "on")
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)

    hass.states.async_set("input_boolean.focus_mode", "on")
    await hass.async_block_till_done()

    assert hass.states.get("input_boolean.bedroom_auto_on_restore_state").state == "on"
    assert hass.states.get("input_boolean.bedroom_focus_override_active").state == "on"
    assert hass.states.get("input_boolean.bedroom_auto_on_enabled").state == "off"
    assert hass.states.get("light.desk_light").state == "on"



async def test_focus_cannot_stay_on_while_sleep_is_active(
    hass,
    focus_mode_lighting_config,
    switch_service_calls,
    input_boolean_service_calls,
    light_service_calls,
) -> None:
    """Sleep mode should immediately reject Focus taking ownership."""

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "on")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_restore_state", "on")
    hass.states.async_set("input_boolean.bedroom_sleep_override_active", "on")
    hass.states.async_set("input_boolean.bedroom_focus_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)

    hass.states.async_set("input_boolean.focus_mode", "on")
    await hass.async_block_till_done()

    assert hass.states.get("input_boolean.focus_mode").state == "off"
    assert hass.states.get("input_boolean.bedroom_auto_on_restore_state").state == "on"
    assert hass.states.get("input_boolean.bedroom_focus_override_active").state == "off"



async def test_focus_start_records_off_state_when_main_al_was_already_off(
    hass,
    focus_mode_lighting_config,
    switch_service_calls,
    input_boolean_service_calls,
    light_service_calls,
) -> None:
    """Focus entry should preserve a prior AL opt-out instead of forcing restore-on."""

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "off")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_restore_state", "on")
    hass.states.async_set("input_boolean.bedroom_sleep_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_focus_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)

    hass.states.async_set("input_boolean.focus_mode", "on")
    await hass.async_block_till_done()

    assert hass.states.get("input_boolean.bedroom_auto_on_restore_state").state == "off"
    assert hass.states.get("input_boolean.bedroom_focus_override_active").state == "on"
    assert hass.states.get("input_boolean.bedroom_auto_on_enabled").state == "off"


async def test_focus_end_restores_main_al_and_reapplies_it_when_saved_on(
    hass,
    focus_mode_lighting_config,
    switch_service_calls,
    input_boolean_service_calls,
    light_service_calls,
) -> None:
    """Focus exit should restore AL ownership when Focus started from normal AL mode."""

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "off")
    hass.states.async_set("input_boolean.focus_mode", "on")
    hass.states.async_set("input_boolean.bedroom_auto_on_restore_state", "on")
    hass.states.async_set("input_boolean.bedroom_sleep_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_focus_override_active", "on")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)

    hass.states.async_set("input_boolean.focus_mode", "off")
    await hass.async_block_till_done()

    assert hass.states.get("input_boolean.bedroom_auto_on_enabled").state == "on"
    assert hass.states.get("input_boolean.bedroom_focus_override_active").state == "off"


async def test_focus_end_keeps_main_al_off_when_saved_off(
    hass,
    focus_mode_lighting_config,
    switch_service_calls,
    input_boolean_service_calls,
    light_service_calls,
) -> None:
    """Focus exit should respect a previously disabled main AL switch."""

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "off")
    hass.states.async_set("input_boolean.focus_mode", "on")
    hass.states.async_set("input_boolean.bedroom_auto_on_restore_state", "off")
    hass.states.async_set("input_boolean.bedroom_sleep_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_focus_override_active", "on")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)

    hass.states.async_set("input_boolean.focus_mode", "off")
    await hass.async_block_till_done()

    assert hass.states.get("input_boolean.bedroom_auto_on_enabled").state == "off"
    assert hass.states.get("input_boolean.bedroom_focus_override_active").state == "off"




async def test_rejected_focus_during_sleep_does_not_turn_off_desk_light(
    hass,
    focus_mode_lighting_config,
    switch_service_calls,
    input_boolean_service_calls,
    light_service_calls,
) -> None:
    """Rejected Focus should not run desk-light cleanup if Focus never took ownership."""

    hass.states.async_set("input_boolean.automations_enabled", "on")
    hass.states.async_set("input_boolean.sleeping_mode", "on")
    hass.states.async_set("input_boolean.focus_mode", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_restore_state", "on")
    hass.states.async_set("input_boolean.bedroom_sleep_override_active", "on")
    hass.states.async_set("input_boolean.bedroom_focus_override_active", "off")
    hass.states.async_set("input_boolean.bedroom_auto_on_enabled", "off")
    hass.states.async_set("light.bedroom_lights", "off")
    hass.states.async_set("sensor.myggspray_wrlss_mtn_sensor_illuminance", "5")
    hass.states.async_set("light.desk_light", "on")
    await hass.async_block_till_done()

    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)

    hass.states.async_set("input_boolean.focus_mode", "on")
    await hass.async_block_till_done()

    assert hass.states.get("input_boolean.focus_mode").state == "off"
    assert hass.states.get("input_boolean.bedroom_focus_override_active").state == "off"
    assert hass.states.get("light.desk_light").state == "on"


async def test_focus_desk_on_rechecks_master_after_group_off(hass, focus_mode_lighting_config, input_boolean_service_calls, light_service_calls):
    for name, state in {"input_boolean.automations_enabled":"on", "input_boolean.sleeping_mode":"off", "input_boolean.focus_mode":"off", "input_boolean.bedroom_auto_on_restore_state":"off", "input_boolean.bedroom_sleep_override_active":"off", "input_boolean.bedroom_focus_override_active":"off", "input_boolean.bedroom_auto_on_enabled":"on", "light.bedroom_lights":"on", "light.desk_light":"off"}.items():
        hass.states.async_set(name, state)
    assert await async_setup_component(hass, "automation", focus_mode_lighting_config)
    async def interrupted(call):
        light_service_calls.append(call)
        hass.states.async_set("input_boolean.automations_enabled", "off")
        hass.states.async_set("light.bedroom_lights", "off", context=call.context)
    hass.services.async_register("light", "turn_off", interrupted)
    hass.states.async_set("input_boolean.focus_mode", "on")
    await hass.async_block_till_done()
    assert [call.service for call in light_service_calls] == ["turn_off"]
    assert hass.states.is_state("light.desk_light", "off")
