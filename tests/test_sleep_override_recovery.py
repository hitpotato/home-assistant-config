"""Regression for delayed override availability and partial Sleep-entry errors.

Use real HA automations and input_boolean helpers for lock ownership.
Only the lamp transport and optional clock are synthetic.
"""
import asyncio
from datetime import timedelta

import pytest
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from test_bedroom_mode_transitions import (
    bedroom, change, assert_restored, MASTER, SLEEP, FOCUS,
    SLEEP_LOCK, FOCUS_LOCK, AUTO, SAVED, GROUP, DESK,
)

RULE="automation.state_sync_sleep_mode_lighting"
WINDOW="light.window_light"

async def settled(hass):
    # Deliberately let the mode-completion callback finish before the lock
    # recovers. In the old test, immediate recovery could win that race.
    await hass.async_block_till_done()
    await asyncio.sleep(0.1)
    await hass.async_block_till_done()

async def drain():
    for _ in range(60):
        await asyncio.sleep(0)

def invalidate(hass,entity,invalid):
    if invalid == "missing":
        hass.states.async_remove(entity)
    else:
        hass.states.async_set(entity,invalid)

@pytest.mark.parametrize("mode,owner,other",[(SLEEP,SLEEP_LOCK,FOCUS_LOCK),(FOCUS,FOCUS_LOCK,SLEEP_LOCK)])
@pytest.mark.parametrize("which",["owner","other","both"])
@pytest.mark.parametrize("invalid",["unknown","unavailable","missing"])
async def test_delayed_owned_lock_recovery(hass,bedroom,mode,owner,other,which,invalid):
    await bedroom("on",mode)
    if which in ("owner","both"): invalidate(hass,owner,invalid)
    if which in ("other","both"): invalidate(hass,other,invalid)
    await change(hass,mode,"off")
    await settled(hass)
    assert hass.states.is_state(AUTO,"off")
    if which in ("owner","both"):
        hass.states.async_set(owner,"on")
        await settled(hass)
        if which=="both":
            assert hass.states.is_state(owner,"on")
            assert hass.states.is_state(AUTO,"off")
    if which in ("other","both"):
        hass.states.async_set(other,"off")
        await settled(hass)
    assert_restored(hass,"on")

@pytest.mark.parametrize("mode,owner",[(SLEEP,SLEEP_LOCK),(FOCUS,FOCUS_LOCK)])
async def test_returning_off_lock_does_not_invent_ownership(hass,bedroom,mode,owner):
    await bedroom("on",mode)
    hass.states.async_set(owner,"unavailable")
    await change(hass,mode,"off")
    await settled(hass)
    hass.states.async_set(owner,"off")
    await settled(hass)
    assert hass.states.is_state(AUTO,"off")
    assert hass.states.is_state(owner,"off")
    assert hass.states.is_state(SAVED,"on")

@pytest.mark.parametrize("mode,owner,other",[(SLEEP,SLEEP_LOCK,FOCUS_LOCK),(FOCUS,FOCUS_LOCK,SLEEP_LOCK)])
async def test_active_mode_lock_return_preserves_saved_preference(hass,bedroom,mode,owner,other,light_service_calls):
    await bedroom("on",mode)
    hass.states.async_set(owner,"unavailable")
    hass.states.async_set(other,"unknown")
    await change(hass,AUTO,"on")
    await settled(hass)
    hass.states.async_set(owner,"on")
    await settled(hass)
    assert hass.states.is_state(AUTO,"on")
    hass.states.async_set(other,"off")
    await settled(hass)
    assert hass.states.is_state(AUTO,"off")
    assert hass.states.is_state(owner,"on")
    assert hass.states.is_state(SAVED,"on")
    assert not light_service_calls

@pytest.fixture
async def sleep_entry(hass,configuration_yaml,sleep_mode_lighting_config,light_service_calls):
    flags=configuration_yaml["input_boolean"]
    for entity,value in {MASTER:True,SLEEP:False,FOCUS:False,SLEEP_LOCK:False,
                         FOCUS_LOCK:False,AUTO:True,SAVED:False}.items():
        flags[entity.split(".")[1]]["initial"]=value
    assert await async_setup_component(hass,"input_boolean",{"input_boolean":flags})
    for entity in (WINDOW,DESK,"light.bed_light","light.tv_light"):
        hass.states.async_set(entity,"off")
    hass.states.async_set(GROUP,"off",{"entity_id":[WINDOW,DESK,"light.bed_light","light.tv_light"]})
    assert await async_setup_component(hass,"automation",sleep_mode_lighting_config)
    await hass.async_block_till_done()
    return light_service_calls

async def tick(hass,freezer,seconds):
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass,dt_util.utcnow())
    await drain()

@pytest.mark.freeze_time("2026-05-05 23:00:00-07:00")
@pytest.mark.parametrize("fail_at",[1,2,4,6,None])
async def test_sleep_optional_flash_ends_in_single_final_off(hass,sleep_entry,freezer,fail_at,caplog):
    calls=sleep_entry
    async def partial(call):
        calls.append(call)
        hass.states.async_set(GROUP,"on",context=call.context)
        # Responsive member obeys; another member's transport raised.
        hass.states.async_set(WINDOW,"on",context=call.context)
        if len(calls)==fail_at:
            raise HomeAssistantError("synthetic partial Sleep group failure")
    async def off(call):
        calls.append(call)
        hass.states.async_set(GROUP,"off",context=call.context)
        hass.states.async_set(WINDOW,"off",context=call.context)
    hass.services.async_register("light","turn_on",partial)
    hass.services.async_register("light","turn_off",off)
    await change(hass,SLEEP,"on")
    await drain()
    for _ in range(10): await tick(hass,freezer,1.1)
    num_on=fail_at or 6
    assert [call.service for call in calls]==["turn_on"]*num_on+["turn_off"]
    assert [call.data["brightness_pct"] for call in calls[:-1]]==([1,15]*3)[:num_on]
    assert hass.states.is_state(WINDOW,"off")
    assert hass.states.is_state(SLEEP_LOCK,"on") and hass.states.is_state(AUTO,"off")
    if fail_at: assert "synthetic partial Sleep group failure" in caplog.text

@pytest.mark.freeze_time("2026-05-05 23:00:00-07:00")
@pytest.mark.parametrize("interrupt",[MASTER,SLEEP,FOCUS,SLEEP_LOCK,AUTO])
async def test_sleep_failed_flash_does_not_shutdown_after_control_loss(hass,sleep_entry,freezer,interrupt):
    calls=sleep_entry
    async def partial(call):
        calls.append(call)
        hass.states.async_set(GROUP,"on",context=call.context)
        # A mode becoming unreadable must not launch a separate new wake
        # scene, but also must invalidate the original entry epoch.
        hass.states.async_set(interrupt,{"input_boolean.automations_enabled":"off",
            "input_boolean.sleeping_mode":"unavailable","input_boolean.focus_mode":"on",
            "input_boolean.bedroom_sleep_override_active":"unavailable",
            "input_boolean.bedroom_auto_on_enabled":"on"}[interrupt])
        raise HomeAssistantError("synthetic partial Sleep group failure")
    hass.services.async_register("light","turn_on",partial)
    await change(hass,SLEEP,"on")
    await drain()
    await tick(hass,freezer,0.2)
    assert [call.service for call in calls]==["turn_on"]

@pytest.mark.freeze_time("2026-05-05 23:00:00-07:00")
@pytest.mark.parametrize("source,target,blocked",[
    ("direct",WINDOW,True),("direct",GROUP,False),("direct","all",False),
    ("homekit",WINDOW,True),("homekit",GROUP,False),
    ("direct","light.unrelated",False),("homekit","light.unrelated",False),
    ("anonymous",GROUP,False),
])
async def test_sleep_newer_explicit_light_intent_can_supersede_cleanup(hass,sleep_entry,freezer,source,target,blocked):
    calls=sleep_entry
    entered=asyncio.Event()
    release=asyncio.Event()
    context=Context(user_id="explicit-user") if source=="direct" else Context()
    async def partial(call):
        calls.append(call)
        if call.context.id==context.id:
            if target in (WINDOW,GROUP,"all"): hass.states.async_set(WINDOW,"on",{"brightness":200},context=context)
            return
        hass.states.async_set(GROUP,"on",context=call.context)
        entered.set()
        if blocked: await release.wait()
        raise HomeAssistantError("synthetic partial Sleep group failure")
    hass.services.async_register("light","turn_on",partial)
    await change(hass,SLEEP,"on")
    await drain()
    await asyncio.wait_for(entered.wait(),timeout=2)
    # Unblocked failures have entered the final 150 ms drain. Blocked calls
    # simulate transport still in flight during manual takeover.
    if source=="homekit":
        hass.bus.async_fire("homekit_state_change",{"entity_id":target,"display_name":"Synthetic accessory",
            "service":"turn_on","value":"Set state to True"},context=context)
    try:
        await hass.services.async_call("light","turn_on",{"entity_id":target,"brightness_pct":80},context=context,blocking=True)
        await drain()
    finally:
        release.set()
    await drain()
    for _ in range(3): await tick(hass,freezer,1)
    affected=target in (WINDOW,GROUP,"all") and source in ("direct","homekit")
    assert [call.service for call in calls]==(["turn_on","turn_on"] if affected else ["turn_on","turn_on","turn_off"])
    assert hass.states.is_state(SLEEP_LOCK,"on") and hass.states.is_state(AUTO,"off")
    if affected: assert hass.states.get(WINDOW).attributes["brightness"]==200


@pytest.mark.freeze_time("2026-05-05 10:30:00-07:00")
@pytest.mark.parametrize("mode,owner,other",[(SLEEP,SLEEP_LOCK,FOCUS_LOCK),(FOCUS,FOCUS_LOCK,SLEEP_LOCK)])
async def test_sibling_lock_becomes_unavailable_during_restore(hass,bedroom,mode,owner,other,monkeypatch,freezer):
    from homeassistant.components.input_boolean import InputBoolean

    await bedroom("on",mode)
    entered=asyncio.Event()
    release=asyncio.Event()
    original=InputBoolean.async_turn_on
    async def delayed_restore(self,**kwargs):
        if self.entity_id==AUTO and not entered.is_set():
            entered.set()
            await release.wait()
        await original(self,**kwargs)
    monkeypatch.setattr(InputBoolean,"async_turn_on",delayed_restore)
    try:
        await change(hass,mode,"off")
        await drain()
        # Sleep's normal wake sequence may take several seconds before
        # reaching logical preference restoration; advance only offline time.
        for _ in range(9):
            if entered.is_set(): break
            await tick(hass,freezer,1.1)
        await asyncio.wait_for(entered.wait(),timeout=2)
        hass.states.async_set(other,"unavailable")
        await drain()
    finally:
        release.set()
    await drain()
    await hass.async_block_till_done()
    # The in-flight service was already issued; it may complete, but it
    # cannot release ownership while the sibling lock is unreadable.
    assert hass.states.is_state(owner,"on")
    assert hass.states.is_state(other,"unavailable")
    hass.states.async_set(other,"off")
    await drain()
    await hass.async_block_till_done()
    assert_restored(hass,"on")


@pytest.mark.freeze_time("2026-05-05 23:00:00-07:00")
async def test_rejected_focus_intent_during_entry_does_not_strand_sleep_lights(hass,bedroom,light_service_calls,freezer):
    await bedroom("on")
    entered=asyncio.Event()
    release=asyncio.Event()
    async def partial(call):
        light_service_calls.append(call)
        hass.states.async_set(GROUP,"on",context=call.context)
        entered.set()
        await release.wait()
        raise HomeAssistantError("synthetic partial Sleep group failure")
    hass.services.async_register("light","turn_on",partial)
    await change(hass,SLEEP,"on")
    await drain()
    await asyncio.wait_for(entered.wait(),timeout=2)
    try:
        # Advance frozen time so the rejected request has a new timestamp.
        await tick(hass,freezer,0.5)
        # The actual Focus sync rejects this request because Sleep still owns
        # the room. No new mode or lamp owner may have been established.
        await change(hass,FOCUS,"on")
        await drain()
        assert hass.states.is_state(FOCUS,"off")
        assert hass.states.is_state(FOCUS_LOCK,"off")
        assert hass.states.is_state(SLEEP,"on") and hass.states.is_state(SLEEP_LOCK,"on")
        assert hass.states.is_state(AUTO,"off")
    finally:
        release.set()
    await drain()
    await tick(hass,freezer,0.2)
    assert [call.service for call in light_service_calls]==["turn_on","turn_off"]
    assert hass.states.is_state(GROUP,"off")


@pytest.mark.freeze_time("2026-05-05 23:00:00-07:00")
async def test_actual_focus_transfer_cancels_sleep_entry_cleanup(hass,bedroom,light_service_calls,freezer):
    await bedroom("on")
    entered=asyncio.Event()
    release=asyncio.Event()
    async def on(call):
        light_service_calls.append(call)
        if not entered.is_set():
            hass.states.async_set(GROUP,"on",context=call.context)
            entered.set()
            await release.wait()
            raise HomeAssistantError("synthetic partial Sleep group failure")
        hass.states.async_set(DESK,"on",context=call.context)
    hass.services.async_register("light","turn_on",on)
    await change(hass,SLEEP,"on")
    await drain()
    await asyncio.wait_for(entered.wait(),timeout=2)
    try:
        # Unlike a rejected Focus attempt during Sleep, leaving Sleep and
        # establishing a real Focus owner supersedes old Sleep cleanup.
        await change(hass,SLEEP,"off")
        await drain()
        await change(hass,FOCUS,"on")
        await drain()
    finally:
        release.set()
    await drain()
    await tick(hass,freezer,0.2)
    await tick(hass,freezer,1)
    assert hass.states.is_state(FOCUS,"on") and hass.states.is_state(FOCUS_LOCK,"on")
    assert hass.states.is_state(SLEEP,"off") and hass.states.is_state(SLEEP_LOCK,"off")
    assert hass.states.is_state(DESK,"on")
    assert [(c.service,c.data.get("entity_id")) for c in light_service_calls]==[
        ("turn_on",[GROUP]),("turn_off",[GROUP]),("turn_on",[DESK])]
