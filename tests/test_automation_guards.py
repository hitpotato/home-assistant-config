from __future__ import annotations

from typing import Any


MASTER_TOGGLE_ENTITY_ID = "input_boolean.automations_enabled"
# Manual intent is bookkeeping, not device control. It must stay durable
# through a master pause, including a new Sleep session while paused.
MANUAL_NIGHT_LIGHT_OBSERVER_ID = "1775000000006"
MANUAL_NIGHT_LIGHT_HELPER = "input_boolean.bedroom_night_light_manual_hold"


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
        if automation.get("id") == MANUAL_NIGHT_LIGHT_OBSERVER_ID:
            continue
        conditions = automation.get("conditions") or []
        first_condition = conditions[0] if conditions else None

        if not isinstance(first_condition, dict) or not is_master_toggle_condition(first_condition):
            missing_aliases.append(str(automation.get("alias", automation.get("id"))))

    assert missing_aliases == []



def test_master_independent_night_light_observer_only_updates_manual_hold(
    automations_yaml: list[dict[str, Any]],
) -> None:
    """The sole exception may record intent, never operate lights or other devices."""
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
