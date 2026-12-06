import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.radio_frequency import DATA_COMPONENT, RadioFrequencyReceivedSignal
from homeassistant.exceptions import HomeAssistantError

from custom_components.harf_polygroup.native import receivers
from custom_components.harf_polygroup.protocol import (
    Command,
    Mode,
    Model,
    encode,
    repeat_period,
    repeat_slots,
)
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


async def test_isolation_honors_each_siblings_report_to_relay_delay(rig, radios):
    create, manager, transitions = rig
    target = await create(plug="target", plug_delay=100)
    a = await create(plug="one", plug_delay=100)
    b = await create(plug="two", plug_delay=1600)
    for tree in (target, a, b):
        tree.rf = Estimate(True, Mode.STEADY_WHITE)
        tree.desired = True
    sent = []
    radios[0].sent = lambda _: sent.append(manager.clock.now())
    await target.operate("on", Mode.STEADY_COLOR)
    off_at = {eid: when for eid, state, when in transitions if state == "off"}
    on_at = {eid: when for eid, state, when in transitions if state == "on"}
    assert sent[0] == pytest.approx(max(off_at["switch.one"] + 0.5, off_at["switch.two"] + 2))
    burst = encode(target.model, Command.NEXT)
    assert sent[1] - sent[0] == pytest.approx((burst.duration + burst.silence) / 1e6)
    assert on_at["switch.two"] >= off_at["switch.two"] + 2
    assert on_at["switch.one"] >= on_at["switch.two"] + 3.1
    assert len(transitions) == 4 and target.rf.mode == Mode.STEADY_COLOR


async def test_live_delay_update_waits_for_sibling_isolation_and_updates_next_operation(
    hass, rig, radios
):
    create, manager, transitions = rig
    target = await create(plug="target")
    sibling = await create(plug="sibling")
    for tree in (target, sibling):
        tree.rf = Estimate(True, Mode.STEADY_WHITE)
        tree.desired = True
    submitted, release = asyncio.Event(), asyncio.Event()
    entry = hass.config_entries.async_get_entry(sibling.entry_id)
    original = radios[0].async_send_command

    async def send(command):
        await original(command)
        submitted.set()
        await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            operation = asyncio.create_task(target.operate("on", Mode.FADING_WHITE))
            try:
                await submitted.wait()
                assert sibling.plug.on is False
                setting = asyncio.create_task(sibling.set_plug_delay(1500))
                await asyncio.sleep(0)
                assert not setting.done() and sibling.plug.delay_ms == 0
                assert entry.data["smart_plug_delay"] == 0
            finally:
                release.set()
            await asyncio.gather(operation, setting)
    assert sibling.plug.on and entry.data["smart_plug_delay"] == sibling.plug.delay_ms == 1500
    assert [value for _, value, _ in transitions] == ["off", "on"]

    sent = []
    radios[0].sent = lambda _: sent.append(manager.clock.now())
    await target.operate("on", Mode.STEADY_COLOR)
    assert len(sent) == 1
    off_at = transitions[-2][2]
    assert sent[0] - off_at == pytest.approx((sibling.supply.discharge + 1500) / 1000)
    assert [value for _, value, _ in transitions] == ["off", "on", "off", "on"]


async def test_captured_shared_address_press_across_receiver_subscriptions(
    hass, rig, radios, captured_frames
):
    create, manager, _ = rig
    first = radios[1]
    second = type(first)()
    second._attr_unique_id = "second_receiver"
    await hass.data[DATA_COMPONENT].async_add_entities([second])
    target = await create(plug="one", receiver=first)
    sibling = await create(plug="two", receiver=second)
    target.rf = Estimate(True, Mode.STEADY_WHITE)
    sibling.rf = Estimate(True, Mode.STEADY_WHITE)
    hass.states.async_set("switch.two", "off")
    await hass.async_block_till_done()
    manager.clock.time += 2
    rev = target.group.revision
    callbacks = [
        [555, -10000],
        *[list(captured_frames[Model.PDT005])] * 6,
        list(captured_frames["pdt005_incomplete"]),
    ]
    for pulses in callbacks:
        first.emit(RadioFrequencyReceivedSignal(pulses))
        manager.clock.time += 0.01
        second.emit(RadioFrequencyReceivedSignal(pulses))
        manager.clock.time += 0.115
    assert target.group.revision == rev + 1
    assert target.rf.mode == Mode.FADING_WHITE
    assert sibling.rf.mode == Mode.STEADY_WHITE and not sibling.desired
    assert not radios[0].commands


@pytest.mark.parametrize(
    "heard",
    [
        (range(6), range(6)),
        (range(6), range(2, 6)),
        (range(2, 6), range(6)),
        ((0, 3), (2, 4, 5)),
        ((2, 4, 5), (0, 3)),
        None,
    ],
)
async def test_asymmetric_rx_does_not_double_apply_a_brightness_press(
    hass, rig, radios, captured_frames, heard
):
    create, manager, _ = rig
    model = Model.PDT002
    first = radios[1]
    second = first
    if heard is not None:
        second = type(first)()
        second._attr_unique_id = "other_rx"
        await hass.data[DATA_COMPONENT].async_add_entities([second])
    else:
        heard = ((0, 2, 5), ())
    target = await create(model, plug="one", receiver=first)
    sibling = await create(model, plug="two", receiver=second)
    target.rf = Estimate(True, Mode.STEADY_WHITE, 8, 11)
    sibling.rf = Estimate(True, Mode.STEADY_WHITE, 6, 4)
    hass.states.async_set("switch.two", "off")
    await hass.async_block_till_done()
    start = manager.clock.now() + 2
    revision = target.group.revision
    period = repeat_period(model)
    offsets = (
        (0.004, 0.009, 0.018, 0.012, 0.007, 0.017),
        (0.032, 0.035, 0.033, 0.039, 0.041, 0.025),
    )
    deliveries = [
        (start + slot * period + offsets[rx_idx][slot], receiver)
        for rx_idx, (receiver, slots) in enumerate(zip((first, second), heard, strict=True))
        for slot in slots
    ]
    for at, receiver in sorted(deliveries):
        manager.clock.time = at
        receiver.emit(RadioFrequencyReceivedSignal(list(captured_frames[model])))
        assert target.group.revision == revision + 1
        assert target.rf == Estimate(True, Mode.STEADY_WHITE, 7, 11)
    assert sibling.rf.white == 6
    assert not radios[0].commands


async def test_rx_reconnect_and_explicit_new_press_across_receivers(hass, rig, radios):
    create, manager, _ = rig
    model = Model.PDT002
    first = radios[1]
    second = type(first)()
    second._attr_unique_id = "other_rx"
    await hass.data[DATA_COMPONENT].async_add_entities([second])
    target = await create(model, plug="target", receiver=first)
    await create(model, plug="sibling", receiver=second)
    hass.states.async_set("switch.sibling", "off")
    await hass.async_block_till_done()
    start = manager.clock.time + 2
    target.rf = Estimate(True, Mode.STEADY_WHITE, 8, 11)
    revision = target.group.revision
    period = repeat_period(model)

    def emit(receiver, cmd, slot, *, marked=False):
        manager.clock.time = start + slot * period
        frame = list(encode(model, cmd).pulses[:67])
        if marked:
            frame[0] = 12400
        receiver.emit(RadioFrequencyReceivedSignal([*frame, -10000]))

    emit(first, Command.NEXT, 0, marked=True)
    emit(second, Command.NEXT, 2)
    second._attr_available = False
    second.async_write_ha_state()
    await hass.async_block_till_done()
    second._attr_available = True
    second.async_write_ha_state()
    await hass.async_block_till_done()
    emit(second, Command.NEXT, 3)
    assert target.group.revision == revision + 1 and target.rf.mode == Mode.FADING_WHITE
    emit(second, Command.NEXT, repeat_slots(model) - 0.4, marked=True)
    emit(first, Command.NEXT, repeat_slots(model) - 0.3, marked=True)
    assert target.group.revision == revision + 2 and target.rf.mode == Mode.STEADY_COLOR
    # Another receiver observes a different command within the timing window.
    emit(first, Command.DOWN, repeat_slots(model) + 1)
    assert target.group.revision == revision + 3
    assert (target.rf.white, target.rf.color) == (8, 10)


async def test_batched_framed_presses_correlate_individually(hass, rig, radios):
    create, manager, _ = rig
    model = Model.PDT002
    first = radios[1]
    second = type(first)()
    second._attr_unique_id = "other_rx"
    await hass.data[DATA_COMPONENT].async_add_entities([second])
    target = await create(model, plug="target", receiver=first)
    await create(model, plug="sibling", receiver=second)
    hass.states.async_set("switch.sibling", "off")
    await hass.async_block_till_done()
    manager.clock.time += 2
    target.rf = Estimate(True, Mode.STEADY_WHITE, 8, 11)
    revision = target.group.revision
    frame = [12400, *encode(model, Command.NEXT).pulses[1:67]]
    for receiver in (first, second):
        # Both provider callbacks contain two explicit OEM starts.
        receiver.emit(RadioFrequencyReceivedSignal(frame * 2))
        manager.clock.time += 0.02
        assert target.group.revision == revision + 2
        assert target.rf.mode == Mode.STEADY_COLOR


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
