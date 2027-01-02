from __future__ import annotations

from typing import Any


MASTER_TOGGLE_ENTITY_ID = "input_boolean.automations_enabled"
# Manual intent is bookkeeping, not device control. It must stay durable
# through a master pause, including a new Sleep session while paused.
MANUAL_NIGHT_LIGHT_OBSERVER_ID = "1775000000006"
MANUAL_NIGHT_LIGHT_HELPER = "input_boolean.bedroom_night_light_manual_hold"
# These exact two alert controllers must observe a master disable to end the
# current air-quality episode. Only their own marker bookkeeping may proceed.
AIR_QUALITY_CONTROLLERS = {
    "1770454261000": ("input_text.pm25_notified_episode", "sensor.alpstuga_air_quality_monitor_pm2_5", 40),
    "1770455525782": ("input_text.co2_notified_episode", "sensor.alpstuga_air_quality_monitor_carbon_dioxide", 1000),
}


def is_master_toggle_condition(condition: dict[str, Any]) -> bool:
    """Return True when a condition is the repo-wide automation gate."""
    return (
        condition.get("condition") == "state"
        and condition.get("entity_id") == MASTER_TOGGLE_ENTITY_ID
        and condition.get("state") == "on"
    )


def test_all_automations_include_master_toggle_condition(
    automations_yaml: list[dict[str, Any]],
) -> None:
    """Keep every tracked automation behind the same repo-wide enable switch."""
    missing_aliases: list[str] = []

    for automation in automations_yaml:
        if automation.get("id") in {MANUAL_NIGHT_LIGHT_OBSERVER_ID, *AIR_QUALITY_CONTROLLERS}:
            continue
        conditions = automation.get("conditions") or []
        first_condition = conditions[0] if conditions else None

        if not isinstance(first_condition, dict) or not is_master_toggle_condition(first_condition):
            missing_aliases.append(str(automation.get("alias", automation.get("id"))))

    assert missing_aliases == []



def test_master_independent_night_light_observer_only_updates_manual_hold(
    automations_yaml: list[dict[str, Any]],
) -> None:
    """The manual-intent exception may record intent, never operate lights or other devices."""
    observer = next(a for a in automations_yaml if a.get("id") == MANUAL_NIGHT_LIGHT_OBSERVER_ID)
    # Lock the exception to precisely its two helper-only service actions.
    assert len(observer["actions"]) == 1
    branches = observer["actions"][0]
    assert set(branches) == {"choose", "default"}
    choices = branches["choose"]
    assert len(choices) == 1
    chosen = choices[0]
    assert set(chosen) == {"conditions", "sequence"}
    assert chosen["sequence"] == [
        {"condition": "state", "entity_id": "input_boolean.sleeping_mode", "state": "on"},
        {"action": "input_boolean.turn_off", "target": {"entity_id": MANUAL_NIGHT_LIGHT_HELPER}},
    ]
    assert branches["default"] == [
        {"condition": "state", "entity_id": "input_boolean.sleeping_mode", "state": "on"},
        {"action": "input_boolean.turn_on", "target": {"entity_id": MANUAL_NIGHT_LIGHT_HELPER}},
    ]


def test_master_independent_air_controller_can_only_clear_own_marker(
    automations_yaml: list[dict[str, Any]], configuration_yaml: dict[str, Any]
) -> None:
    """The explicit air-quality bookkeeping exception cannot bypass output gates."""
    master_on = "is_state('input_boolean.automations_enabled', 'on')"

    def service_actions(node):
        if isinstance(node, dict):
            if "action" in node:
                yield node
            for value in node.values():
                yield from service_actions(value)
        elif isinstance(node, list):
            for value in node:
                yield from service_actions(value)

    by_id = {item["id"]: item for item in automations_yaml}
    for automation_id, (marker, sensor, limit) in AIR_QUALITY_CONTROLLERS.items():
        actions = by_id[automation_id]["actions"]
        high = f"{master_on} and states(sensor) | float(0) > {limit}"
        same_record = "(states(marker) | from_json({})) == record"
        expected_gate = f"{{{{ {high} and {same_record} }}}}"
        # Before checking the master switch only immutable variables may be
        # assigned. The disabled/invalid branch clears just the named marker
        # and then unconditionally stops the entire automation.
        assert set(actions[0]) == {"variables"}
        assert actions[0]["variables"]["marker"] == marker
        assert actions[0]["variables"]["sensor"] == sensor
        assert len(actions[1]["if"]) == 1
        assert actions[1]["if"][0]["condition"] == "template"
        assert " ".join(actions[1]["if"][0]["value_template"].split()) == (
            "{{ not (" + high + ") or (trigger.id in ['reading', 'master'] and not is_state(witness_entity, 'on')) }}"
        )
        assert actions[1]["then"] == [
            {"action": "input_text.set_value", "target": {"entity_id": "{{ marker }}"}, "data": {"value": ""}},
            {"stop": "No continuous enabled high reading"},
        ]
        for step in service_actions(actions):
            assert step["action"] in {
                "input_text.set_value", "persistent_notification.create", "script.air_quality_critical_push"
            }
            if step["action"] == "input_text.set_value":
                assert step["target"] == {"entity_id": "{{ marker }}"}
        # Both independent output paths remain behind the full master, raw
        # reading and episode guards. The wait also wakes immediately on a
        # lost gate; its final guard requires genuine timeout.
        repeat = actions[-1]["repeat"]
        seq = repeat["sequence"]
        assert high in " ".join(repeat["while"][0]["value_template"].split())
        assert master_on in seq[0]["wait_template"]
        assert "not wait.completed and " + high in " ".join(seq[1]["value_template"].split())
        assert same_record in seq[1]["value_template"]
        local_call = list(service_actions(seq[2]))
        assert len(local_call) == 1 and local_call[0]["action"] == "persistent_notification.create"
        push_index = next(i for i, step in enumerate(seq) if step.get("action") == "script.air_quality_critical_push")
        push = seq[push_index]
        assert push["data"] == {"sensor": "{{ sensor }}", "limit": limit, "marker": "{{ marker }}",
                                 "episode_id": "{{ record.id }}", "message": push["data"]["message"]}
        assert seq[push_index - 1] == {"variables": {"result": "surfaced_failure"}}
        assert " ".join(seq[push_index - 2]["value_template"].split()) == expected_gate

    script = configuration_yaml["script air_quality_helpers"]["air_quality_critical_push"]["sequence"]
    # Recheck the gate independently in the called script after scheduling.
    guard = script[0]["value_template"]
    assert master_on in guard
    assert "states(sensor) | float(0) > limit | float" in guard
    assert ".get('id') == episode_id" in guard
    assert ".get('phase') == 'in_flight'" in guard
    script_calls = list(service_actions(script))
    assert len(script_calls) == 1
    assert script_calls[0]["action"].startswith("notify.mobile_app_public_phone_")
