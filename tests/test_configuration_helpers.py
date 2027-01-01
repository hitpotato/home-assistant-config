from __future__ import annotations

from typing import Any
import pytest
from datetime import timedelta
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed


@pytest.mark.parametrize("end", ["cancel", "finish", "expire"])
async def test_hold_default_after_override(hass, bedroom_timer_config, end):
    entity = "timer.bedroom_occupancy_hold"
    assert not bedroom_timer_config["timer"]["bedroom_occupancy_hold"].get("restore", False)
    assert await async_setup_component(hass, "timer", bedroom_timer_config)

    async def call(service, **data):
        await hass.services.async_call("timer", service, {"entity_id": entity, **data}, blocking=True)

    async def advance(seconds):
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=seconds))
        await hass.async_block_till_done()

    await call("start", duration="00:02:00")
    if end == "expire":
        await advance(121)
    else:
        await call(end)
    assert hass.states.is_state(entity, "idle")
    assert hass.states.get(entity).attributes["duration"] == "1:30:00"
    await call("start")
    finish = dt_util.parse_datetime(hass.states.get(entity).attributes["finishes_at"])
    assert 5398 < (finish - dt_util.utcnow()).total_seconds() <= 5400
    await advance(5395)
    assert hass.states.is_state(entity, "active")
    await advance(5401)
    assert hass.states.is_state(entity, "idle")


def test_yaml_defined_input_booleans(configuration_yaml: dict[str, Any]) -> None:
    """Verify input_boolean helpers are properly defined in configuration.yaml."""
    input_booleans = configuration_yaml.get("input_boolean", {})

    # Newly migrated YAML-defined mode flags
    assert "sleeping_mode" in input_booleans
    assert input_booleans["sleeping_mode"].get("name") == "Sleeping Mode"
    # Ensure no initial: so HA state restore works across restarts
    assert "initial" not in input_booleans["sleeping_mode"]

    assert "focus_mode" in input_booleans
    assert input_booleans["focus_mode"].get("name") == "Focus Mode"
    assert "initial" not in input_booleans["focus_mode"]

    # Preserved existing helpers
    assert "automations_enabled" in input_booleans
    assert "bedroom_auto_on_restore_state" in input_booleans
    assert "bedroom_sleep_override_active" in input_booleans
    assert "bedroom_focus_override_active" in input_booleans
    assert "bedroom_auto_on_enabled" in input_booleans
    assert "initial" not in input_booleans["bedroom_auto_on_enabled"]


def test_bedroom_occupancy_template_uses_sony_tv(configuration_yaml: dict[str, Any]) -> None:
    """Use the TV power entity, not the Cast receiver."""
    templates = configuration_yaml.get("template", [])
    binary_sensors = []
    for item in templates:
        if "binary_sensor" in item:
            binary_sensors.extend(item["binary_sensor"])

    occupancy_sensor = next(
        (s for s in binary_sensors if s.get("unique_id") == "bedroom_occupancy_logic_lock"),
        None,
    )
    assert occupancy_sensor is not None
    state_template = occupancy_sensor.get("state", "")

    assert "media_player.bedroom_sony_tv_remote" in state_template
    assert "media_player.sony_tv" not in state_template
    assert "media_player.sony_xr_65a95l_2" not in state_template
