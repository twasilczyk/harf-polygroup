import asyncio

import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.exceptions import HomeAssistantError

from custom_components.harf_polygroup.native import receivers
from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
from custom_components.harf_polygroup.state import Estimate


@pytest.mark.parametrize("reverse", [True, False])
async def test_shared_sequence_one_isolation_window(rig, radios, reverse):
    create, manager, transitions = rig
    trees = [await create(plug=p) for p in ("one", "two")]
    a, b = reversed(trees) if reverse else trees
    for tree in trees:
        tree.rf = Estimate(True, Mode.STEADY_WHITE)
        tree.desired = True
    samples = []
    radios[0].sent = lambda cmd: samples.append((manager.clock.now(), b.plug.on, b.desired, cmd))
    await a.operate("on", Mode.FADING_COLOR)
    assert [value for _, value, _ in transitions] == ["off", "on"]
    assert len(samples) == 3 and all(not plug and desired for _, plug, desired, _ in samples)
    burst = encode(a.model, Command.NEXT)
    for (first, *_), (second, *_) in zip(samples, samples[1:], strict=False):
        assert second - first >= (burst.duration + burst.silence) / 1e6 - 1e-9
    assert all(cmd.repeat_count == 0 for *_, cmd in samples)
    assert transitions[-1][2] >= samples[-1][0] + (burst.duration + burst.period) / 1e6
    assert a.rf.mode == Mode.FADING_COLOR and b.rf.mode == Mode.STEADY_WHITE


async def test_unavailable_and_external_off_sibling(rig, radios, hass):
    create, _, transitions = rig
    a, b = [await create(plug=p) for p in ("one", "two")]
    a.rf = Estimate(True, Mode.STEADY_WHITE)
    for state in ("unavailable", "unknown"):
        hass.states.async_set("switch.two", state)
        await hass.async_block_till_done()
        with pytest.raises(HomeAssistantError):
            await a.operate("manual")
        assert not radios[0].commands
    hass.states.async_set("switch.two", "off")
    await hass.async_block_till_done()
    assert b.desired is False
    await a.operate("manual")
    assert len(radios[0].commands) == 1 and not transitions


async def test_rf_off_sibling_stays_off_and_target_off_is_physical(rig, radios):
    create, _, transitions = rig
    a, b = [await create(plug=p) for p in ("one", "two")]
    b.desired = b.rf.power = False
    await a.operate("manual")
    assert b.plug.on is False and a.desired is False and a.plug.on
    await a.operate("off")
    assert not a.plug.on and len(transitions) == 2 and len(radios[0].commands) == 1


@pytest.mark.parametrize("model", list(Model))
async def test_automatic_and_internal_sync(rig, radios, model):
    create, _, transitions = rig
    tree = await create(model, plug="one")
    await tree.operate("automatic")
    assert tree.desired and tree.plug.on and tree.rf.power
    cyclic = model != Model.PDT015
    assert tree.rf.mode == (Mode.FADING_MIXED if cyclic else Mode.STEADY_WHITE)
    assert len(radios[0].commands) == (4 if cyclic else 1)
    assert len(transitions) == (10 if cyclic else 2)
    tree.rf = Estimate()
    await tree.operate("on", Mode.STEADY_COLOR)
    assert tree.rf.mode == tree.effect == Mode.STEADY_COLOR


async def test_no_plug_sync_required_and_concurrent_shortest_plan(rig, radios):
    create, *_ = rig
    tree = await create(Model.PDT015)
    with pytest.raises(HomeAssistantError):
        await tree.operate("off")
    assert not radios[0].commands
    await tree.operate("manual")
    assert tree.rf.power is tree.desired is False
    await asyncio.gather(
        tree.operate("on", Mode.STEADY_WHITE), tree.operate("on", Mode.STEADY_WHITE)
    )
    assert tree.rf.power and len(radios[0].commands) == 3


async def test_external_command_aborts_and_echo_is_ignored(rig, radios, hass):
    create, _, _ = rig
    a, b = [await create(Model.PDT002, plug=p, receiver=True) for p in ("one", "two")]
    assert radios[1].entity_id in receivers(hass)
    for tree in (a, b):
        tree.rf = Estimate(True, Mode.STEADY_WHITE, 6, 4)
        tree.desired = True

    def emit(cmd):
        rx = radios[1]
        rx.emit(RadioFrequencyReceivedSignal(cmd.get_raw_timings()))
        rx.emit(RadioFrequencyReceivedSignal(list(encode(a.model, Command.UP).pulses)))

    radios[0].sent = emit
    with pytest.raises(HomeAssistantError):
        await a.operate("on", Mode.STEADY_COLOR)
    assert len(radios[0].commands) == 1
    assert b.plug.on and b.desired and b.rf.white == 6
    assert a.rf.color == 4 and a.rf.mode is None


async def test_partial_rf_failure_restores_and_never_retries(rig, radios):
    create, _, _ = rig
    a, b = [await create(plug=p) for p in ("one", "two")]
    a.rf = Estimate(True, Mode.STEADY_WHITE)
    b.rf = Estimate(True, Mode.STEADY_COLOR)

    def fail(_cmd):
        raise HomeAssistantError("radio disconnected")

    radios[0].sent = fail
    with pytest.raises(HomeAssistantError):
        await a.operate("on", Mode.FADING_MIXED)
    assert a.rf.mode is None and a.rf.power
    assert b.plug.on and b.rf.mode == Mode.STEADY_COLOR
    assert len(radios[0].commands) == 1
