"""Interrupt real HA submissions and hold competing operations at known boundaries."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.native import DOMAIN
from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
from custom_components.harf_polygroup.state import Estimate


@pytest.mark.parametrize("override", ["cancel", "switch", "unload"])
async def test_interrupt_during_native_submission(rig, radios, hass, override):
    create, _, _ = rig
    a, b = [await create(plug=p) for p in ("one", "two")]
    for tree in (a, b):
        tree.desired = True
        tree.rf = Estimate(True, Mode.STEADY_WHITE)
    entered, release = asyncio.Event(), asyncio.Event()
    original = radios[0].async_send_command

    async def send(command):
        await original(command)
        entered.set()
        await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        task = asyncio.create_task(a.operate("on", Mode.FADING_COLOR))
        await entered.wait()
        assert not b.plug.on and b.desired
        closing = None
        if override == "cancel":
            task.cancel()
            await asyncio.sleep(0)
            task.cancel()  # A second cancellation must still join the cleanup.
        elif override == "switch":
            await hass.services.async_call(
                "switch", "turn_off", {"entity_id": "switch.two"}, blocking=True
            )
        else:
            closing = asyncio.create_task(a.close())
        await asyncio.sleep(0)
        assert not task.done() and not b.plug.on
        release.set()
        with pytest.raises(asyncio.CancelledError if override == "cancel" else HomeAssistantError):
            await task
        if closing:
            await closing
    assert len(radios[0].commands) == 1
    assert b.plug.on is (override != "switch") and b.desired is (override != "switch")


async def test_different_identities_serialize_at_one_transmitter(rig, radios):
    create, manager, _ = rig
    a = await create(Model.PDT015)
    b = await create(Model.PDT002)
    seen = []

    async def send(command):
        seen.append((command, manager.clock.now()))
        await asyncio.sleep(0)

    with patch.object(radios[0], "async_send_command", send):
        await asyncio.gather(a.operate("manual"), b.operate("manual"))
    assert len(seen) == 2
    first, second = seen
    assert second[1] >= first[1] + (first[0].burst.duration + first[0].burst.silence) / 1e6
    assert a.rf.power is b.rf.power is False


async def test_waiting_identity_transmits_before_next_brightness_step(rig, radios):
    create, manager, _ = rig
    a = await create(Model.PDT015)
    b = await create(Model.PDT002)
    a.rf = Estimate(True, Mode.STEADY_WHITE, 4, 8)
    entered, release, waiting = asyncio.Event(), asyncio.Event(), asyncio.Event()
    sent = []
    transmit = a.radio.send

    async def submit(c):
        assert a.radio.lock.locked()
        sent.append((c, manager.clock.now()))
        if not entered.is_set():
            entered.set()
            await release.wait()

    async def send(model, *args):
        if model is b.model:
            waiting.set()
        await transmit(model, *args)

    with patch.object(a.radio, "send", send), patch.object(radios[0], "async_send_command", submit):
        async with asyncio.timeout(2):
            await a.operate("on", level=8)
            worker = a._brightness_task
            try:
                await entered.wait()
                other = asyncio.create_task(b.operate("manual"))
                await waiting.wait()
            finally:
                release.set()
            await asyncio.gather(worker, other)
    assert [c.frequency for c, _ in sent] == [433895000, 433929360, *[433895000] * 3]
    for (first, first_time), (_, second_time) in zip(sent, sent[1:], strict=False):
        assert second_time - first_time >= (first.burst.duration + first.burst.silence) / 1e6 - 1e-9
    assert a.rf.white == 8 and b.rf.power is False


async def test_partial_discharge_external_power_and_brightness_memory(rig, hass, radios):
    create, manager, _ = rig
    tree = await create(Model.PDT002, plug="one")
    tree.rf = Estimate(False, Mode.FADING_MIXED, 3, 10)
    for off_time in (0.2, 2.0):
        hass.states.async_set("switch.one", "off")
        await hass.async_block_till_done()
        assert tree.desired is False
        manager.clock.time += off_time
        hass.states.async_set("switch.one", "on")
        await hass.async_block_till_done()
        assert (tree.rf.white, tree.rf.color) == (3, 10)
        assert tree.rf.power is (None if off_time < 1.5 else True)
    assert not radios[0].commands


async def test_switch_failure_after_physical_off_restores_sibling(rig, hass, radios):
    create, _, _ = rig
    a, b = [await create(plug=p) for p in ("one", "two")]
    b.desired = True
    b.rf = Estimate(True, Mode.FADING_COLOR)

    async def fail_after_change(call):
        hass.states.async_set(call.data["entity_id"], "off")
        raise HomeAssistantError("provider lost confirmation")

    hass.services.async_register("switch", "turn_off", fail_after_change)
    with pytest.raises(HomeAssistantError):
        await a.operate("manual")
    assert b.plug.on and b.desired and not radios[0].commands


async def test_delayed_echo_and_independent_steady_memory(rig, radios):
    create, manager, _ = rig
    tree = await create(Model.PDT002, receiver=True)
    tree.rf = Estimate(True, Mode.STEADY_WHITE, None, 8)
    await tree.operate("on", Mode.STEADY_WHITE, level=3)
    await tree._brightness_task
    assert len(radios[0].commands) == 14
    assert (tree.rf.white, tree.rf.color) == (3, 8)
    echo = RadioFrequencyReceivedSignal(list(encode(tree.model, Command.UP).pulses))
    radios[1].emit(echo)
    assert tree.rf.white == 3
    manager.clock.time += 1.0
    radios[1].emit(echo)
    assert tree.rf.white == 4 and len(radios[0].commands) == 14
    await tree.operate("on", Mode.STEADY_WHITE, level=3)
    await tree._brightness_task
    assert len(radios[0].commands) == 15 and tree.rf.white == 3


async def test_failed_second_isolation_unwinds_first(rig, radios):
    create, _, _ = rig
    a, b, c = [await create(plug=p) for p in ("one", "two", "three")]
    for tree in (a, b, c):
        tree.desired = True
        tree.rf = Estimate(True, Mode.STEADY_WHITE)

    async def fail(_value):
        raise HomeAssistantError("switch failure")

    with patch.object(c.plug, "set", fail), pytest.raises(HomeAssistantError):
        await a.operate("manual")
    assert b.plug.on and c.plug.on and not radios[0].commands


async def test_unloaded_sibling_fails_closed(rig, radios, hass):
    create, _, _ = rig
    a = await create(plug="one")
    sibling = MockConfigEntry(domain=DOMAIN, data={"model": a.model, "smart_plug": "second"})
    sibling.add_to_hass(hass)
    with pytest.raises(HomeAssistantError):
        await a.operate("manual")
    assert not radios[0].commands
