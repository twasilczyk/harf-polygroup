"""Power and brightness service interactions using the large supply's real timings."""

import asyncio
from unittest.mock import patch

import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.exceptions import HomeAssistantError

from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
from custom_components.harf_polygroup.state import Estimate


async def test_quick_plug_cycle_and_first_rf_deadline(rig, radios):
    create, manager, transitions = rig
    tree = await create(Model.PDT015, plug="large")
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 4, 8)
    clock = manager.clock
    now = clock.now()
    await tree.operate("off")
    await tree.operate("on")
    assert transitions == [("switch.large", "off", now), ("switch.large", "on", now)]
    assert clock.now() == now and tree.desired and not radios[0].commands
    assert tree.rf == Estimate(True, Mode.STEADY_WHITE, 4, 8)

    sent = []
    radios[0].sent = lambda _: sent.append(clock.now())
    await tree.operate("on", Mode.FADING_WHITE)
    assert sent == [now + 1.8]
    assert (tree.rf.white, tree.rf.color) == (4, 8)
    await tree.operate("off")
    await tree.operate("on")
    assert transitions[-1][2] == transitions[-2][2] < tree.group.ready
    assert len(sent) == 1


@pytest.mark.parametrize("power", [False, None])
async def test_quick_cycle_preserves_required_reset(rig, radios, power):
    create, manager, transitions = rig
    tree = await create(Model.PDT015, plug="large")
    tree.rf = Estimate(power, Mode.STEADY_WHITE, 4, 8)
    await tree.operate("off")
    manager.clock.time += 2
    await tree.operate("on")
    assert transitions[-1][2] - transitions[0][2] == pytest.approx(7.3)
    assert tree.rf.power and tree.desired and not radios[0].commands


async def test_off_finishes_only_the_submitted_brightness_command(rig, radios):
    create, manager, transitions = rig
    tree = await create(Model.PDT015, plug="large")
    mode = Mode.STEADY_WHITE
    tree.rf = Estimate(True, mode, 2, 8)
    started, release = asyncio.Event(), asyncio.Event()
    submitted = []

    async def send(command):
        submitted.append(manager.clock.now())
        started.set()
        await release.wait()

    adjust = tree.operate("on", mode, level=12)
    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            await adjust
            adjusting = tree._brightness_task
            await started.wait()
            assert tree.desired is True
            off = asyncio.create_task(tree.operate("off"))
            await asyncio.sleep(0)
            assert tree.plug.on and not off.done()
            release.set()
            await asyncio.gather(adjusting, off)
    assert len(submitted) == 1
    burst = encode(tree.model, Command.UP)
    assert transitions[-1][2] == pytest.approx(submitted[0] + (burst.duration + burst.period) / 1e6)
    assert tree.rf.white == 3 and tree.rf.color == 8 and tree.desired is False


async def test_power_preempts_a_dimmer_waiting_for_the_radio(rig, radios):
    create, _, _ = rig
    tree = await create(Model.PDT015, plug="large")
    tree.rf = Estimate(True, Mode.STEADY_COLOR, 4, 3)
    waiting = asyncio.Event()
    send = tree.radio.send

    async def waiting_to_send(*args):
        waiting.set()
        return await send(*args)

    async with tree.radio.lock, asyncio.timeout(2):
        with patch.object(tree.radio, "send", waiting_to_send):
            await tree.operate("on", Mode.STEADY_COLOR, level=10)
            adjust = tree._brightness_task
            await waiting.wait()
            await tree.operate("off")
            await adjust
    assert not tree.plug.on and not radios[0].commands and tree.rf.color == 3


async def test_slider_replans_latest_target_after_inflight_command(rig, radios):
    create, _, _ = rig
    tree = await create(Model.PDT015)
    tree.rf = Estimate(True, Mode.STEADY_COLOR, 4, 3)
    started, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def send(cmd):
        sent.append(cmd.get_raw_timings())
        started.set()
        await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            await tree.operate("on", Mode.STEADY_COLOR, level=12)
            worker = tree._brightness_task
            await started.wait()
            await tree.operate("on", Mode.STEADY_COLOR, level=2)
            assert tree._brightness_task is worker
            release.set()
            await worker
    assert sent == [
        list(encode(tree.model, c).pulses) for c in (Command.UP, Command.DOWN, Command.DOWN)
    ]
    assert tree.rf == Estimate(True, Mode.STEADY_COLOR, 4, 2)


@pytest.mark.parametrize("interrupt", ["failure", "remote", "plug"])
@pytest.mark.parametrize("target", [8, 13])
async def test_partial_brightness_sequence_invalidates_only_the_active_level(
    rig, radios, hass, interrupt, target, caplog
):
    create, _, transitions = rig
    tree, sibling = [await create(Model.PDT015, plug=p, receiver=True) for p in ("one", "two")]
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 4, 7)
    sibling.rf = Estimate(True, Mode.STEADY_WHITE, 8, 9)
    tree.desired = sibling.desired = True

    def disrupt(_):
        assert sibling.plug.on is False
        if len(radios[0].commands) == 2:
            if interrupt == "failure":
                raise HomeAssistantError("RF send failed")
            if interrupt == "plug":
                hass.states.async_set("switch.one", "off")
            else:
                radios[1].emit(
                    RadioFrequencyReceivedSignal(list(encode(tree.model, Command.DOWN).pulses))
                )

    radios[0].sent = disrupt
    await tree.operate("on", level=target)
    await tree._brightness_task
    assert tree.pending_brightness is None and tree.status == "interrupted"
    assert "Brightness adjustment failed" in caplog.text
    assert len(radios[0].commands) == 2
    assert tree.rf == Estimate(True, Mode.STEADY_WHITE, None, 7)
    assert sibling.rf == Estimate(True, Mode.STEADY_WHITE, 8, 9)
    assert [value for _, value, _ in transitions] == ["off", "on"]


async def test_long_brightness_recovery_keeps_one_isolation_window(rig, radios):
    create, manager, transitions = rig
    tree, sibling = [await create(Model.PDT002, plug=p) for p in ("one", "two")]
    tree.rf = Estimate(True, Mode.STEADY_WHITE, None, 3)
    sibling.rf = Estimate(True, Mode.STEADY_COLOR, 5, 7)
    tree.desired = sibling.desired = True
    estimates = []
    submitted = []

    def observe(_):
        assert sibling.plug.on is False
        estimates.append(tree.rf.white)
        submitted.append(manager.clock.now())

    radios[0].sent = observe
    await tree.operate("on", level=7)
    await tree._brightness_task
    assert len(submitted) == 18
    assert estimates == [None] * 12 + list(range(1, 7))
    assert [value for _, value, _ in transitions] == ["off", "on"]
    assert transitions[-1][2] > submitted[-1]
    assert tree.rf == Estimate(True, Mode.STEADY_WHITE, 7, 3)
    assert sibling.rf == Estimate(True, Mode.STEADY_COLOR, 5, 7)


@pytest.mark.parametrize("boundary", ["cooldown", "completion"])
async def test_retarget_preserves_isolation_across_rf_waits(rig, radios, boundary):
    create, manager, transitions = rig
    a, b = [await create(Model.PDT015, plug=p) for p in ("one", "two")]
    a.desired = b.desired = True
    a.rf = Estimate(True, Mode.STEADY_WHITE, 4, 7)
    b.rf = Estimate(True, Mode.STEADY_WHITE, 8, 9)
    entered, release = asyncio.Event(), asyncio.Event()
    wait_cancelled = asyncio.Event()
    clock = manager.clock
    until = clock.until
    up = encode(a.model, Command.UP)
    elapsed = (up.duration + (up.silence if boundary == "cooldown" else up.period)) / 1e6
    submission = []

    def sent(_):
        assert b.plug.on is False
        submission.append(clock.now())

    async def block(deadline):
        if (
            len(submission) == 1
            and not entered.is_set()
            and deadline == pytest.approx(submission[0] + elapsed)
        ):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                wait_cancelled.set()
                raise
        await until(deadline)

    radios[0].sent = sent
    with patch.object(clock, "until", block):
        async with asyncio.timeout(2):
            await a.operate("on", level=13)
            worker = a._brightness_task
            try:
                await entered.wait()
                assert a.rf.white == (5 if boundary == "cooldown" else 4)
                await a.operate("on", level=9)
                await a.operate("on")
                assert a.pending_brightness.level == 9 and a._brightness_task is worker
                await a.operate("on", level=2)
                assert a.pending_brightness.level == 2
                if boundary == "cooldown":
                    await wait_cancelled.wait()
                else:
                    assert not wait_cancelled.is_set() and len(radios[0].commands) == 1
            finally:
                release.set()
            await worker
    assert a.rf.white == 2 and a.pending_brightness is None and a.status == "estimated"
    assert [value for _, value, _ in transitions] == ["off", "on"]
    assert [c.get_raw_timings() for c in radios[0].commands] == [
        list(encode(a.model, command).pulses) for command in [Command.UP] + [Command.DOWN] * 3
    ]
    assert submission[1] >= submission[0] + (up.duration + up.silence) / 1e6


@pytest.mark.parametrize(
    "action,mode,sibling_request,command",
    [
        ("on", Mode.STEADY_COLOR, False, Command.COLOR),
        ("manual", None, False, Command.TOGGLE),
        ("automatic", None, False, Command.WHITE),
        ("on", Mode.STEADY_COLOR, True, Command.COLOR),
    ],
)
async def test_priority_controls_finish_current_burst_and_stop_dimming(
    rig, radios, action, mode, sibling_request, command
):
    create, _, transitions = rig
    a = await create(Model.PDT015, plug="one")
    b = await create(Model.PDT015, plug="two") if sibling_request else a
    for tree in (a, b):
        tree.desired = True
        tree.rf = Estimate(True, Mode.STEADY_WHITE, 4, 7)
    entered, release, priority = asyncio.Event(), asyncio.Event(), asyncio.Event()
    prioritize = a.group.prioritize_power
    original = radios[0].async_send_command

    def prioritize_control():
        prioritize()
        priority.set()

    async def send(waveform):
        await original(waveform)
        if not entered.is_set():
            entered.set()
            await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            await a.operate("on", level=13)
            worker = a._brightness_task
            try:
                await entered.wait()
                with patch.object(a.group, "prioritize_power", prioritize_control):
                    control = asyncio.create_task(b.operate(action, mode))
                    await priority.wait()
                assert a.pending_brightness is None and len(radios[0].commands) == 1
            finally:
                release.set()
            await asyncio.gather(worker, control)
    assert [c.get_raw_timings() for c in radios[0].commands] == [
        list(encode(a.model, cmd).pulses) for cmd in (Command.UP, command)
    ]
    assert a.rf.white == 5 and a.status == b.status == "estimated"
    if sibling_request:
        assert [(eid, value) for eid, value, _ in transitions] == [
            ("switch.two", "off"),
            ("switch.two", "on"),
            ("switch.one", "off"),
            ("switch.one", "on"),
        ]


async def test_new_control_discards_brightness_queued_behind_the_group_lock(rig, radios):
    create, _, _ = rig
    tree = await create(Model.PDT015, plug="one")
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 4, 7)
    waiting = asyncio.Event()
    prioritize = tree.group.prioritize_power

    def prioritize_control():
        prioritize()
        waiting.set()

    with patch.object(tree.group, "prioritize_power", prioritize_control):
        async with asyncio.timeout(2):
            async with tree.group.lock:
                await tree.operate("on", level=13)
                worker = tree._brightness_task
                off = asyncio.create_task(tree.operate("off"))
                await waiting.wait()
                assert tree.pending_brightness is None
            await asyncio.gather(worker, off)
    assert not radios[0].commands and tree.rf.white == 4 and not tree.plug.on


async def test_mode_aware_status_through_unknown_brightness_recovery(rig, radios):
    create, *_ = rig
    tree = await create(Model.PDT015)
    tree.rf = Estimate(True, Mode.FADING_MIXED, None, None)
    tree.desired = True
    tree.effect = Mode.FADING_MIXED
    assert tree.status == "estimated"
    await tree.operate("on", Mode.STEADY_WHITE)
    assert tree.status == "brightness_unknown"
    observations = []
    radios[0].sent = lambda _: observations.append((tree.rf.white, tree.status, tree.syncing))
    await tree.operate("on", level=3)
    assert tree.status == "synchronizing_brightness"
    await tree._brightness_task
    assert observations == [(None, "synchronizing_brightness", False)] * 12 + [
        (1, "synchronizing_brightness", False),
        (2, "synchronizing_brightness", False),
    ]
    assert tree.status == "estimated" and tree.rf.color is None
    observations.clear()
    await tree.operate("on", level=4)
    await tree._brightness_task
    assert observations == [(3, "estimated", False)]
    await tree.operate("on", Mode.STEADY_COLOR)
    assert tree.status == "brightness_unknown"
    await tree.operate("off")
    assert tree.status == "estimated"


@pytest.mark.parametrize("leave_steady", [False, True])
async def test_preempted_recovery_derives_status_from_remaining_knowledge(
    rig, radios, leave_steady
):
    create, _, _ = rig
    tree = await create(Model.PDT015)
    tree.desired = True
    tree.rf = Estimate(True, Mode.STEADY_WHITE)
    entered, release = asyncio.Event(), asyncio.Event()

    async def send(_):
        if not entered.is_set():
            entered.set()
            await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            await tree.operate("on", level=7)
            worker = tree._brightness_task
            await entered.wait()
            try:
                if leave_steady:
                    change = asyncio.create_task(tree.operate("on", Mode.FADING_WHITE))
                    await asyncio.sleep(0)
                else:
                    tree._prioritize_control()
                assert not tree.syncing
            finally:
                release.set()
            await worker
            if leave_steady:
                await change
    assert tree.rf.white is None and tree.status == (
        "estimated" if leave_steady else "brightness_unknown"
    )


@pytest.mark.parametrize(
    "power,mode,white,color,expected",
    [
        (None, None, None, None, "unknown"),
        (True, None, 5, 8, "unknown"),
        (True, Mode.STEADY_WHITE, None, 8, "brightness_unknown"),
        (True, Mode.STEADY_WHITE, 5, None, "estimated"),
        (True, Mode.FADING_MIXED, None, None, "estimated"),
        (True, Mode.STEADY_COLOR, 5, None, "brightness_unknown"),
        (False, None, None, None, "estimated"),
    ],
)
async def test_primary_and_brightness_status_are_independent(
    rig, power, mode, white, color, expected
):
    create, _, _ = rig
    tree = await create(Model.PDT002)
    tree.rf = Estimate(power, mode, white, color)
    assert tree.status == expected
    tree.syncing = True
    assert tree.status == "synchronizing"
    tree.syncing = False
    tree.status_provenance = "interrupted"
    assert tree.status == "interrupted"
    tree._lost()
    assert tree.status == "unknown"


async def test_pdt005_never_requires_brightness(rig):
    create, _, _ = rig
    tree = await create(Model.PDT005)
    tree.rf = Estimate(True, Mode.STEADY_WHITE)
    assert tree.status == "estimated"
    tree.status_provenance = "restored"
    assert tree.status == "restored"
    tree.remote(Command.NEXT)
    assert tree.status == "estimated"


async def test_retarget_after_saturation_keeps_brightness_recovery_status(rig, radios):
    create, _, _ = rig
    tree = await create(Model.PDT015)
    tree.rf = Estimate(True, Mode.STEADY_WHITE)
    reached, release = asyncio.Event(), asyncio.Event()
    statuses = []

    async def send(_):
        statuses.append(tree.status)
        if len(statuses) == 13:
            reached.set()
            await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            await tree.operate("on", level=4)
            worker = tree._brightness_task
            try:
                await reached.wait()
                assert tree.rf.white == 1
                await tree.operate("on", level=5)
                assert tree.status == "synchronizing_brightness"
            finally:
                release.set()
            await worker
    assert statuses == ["synchronizing_brightness"] * 16
    assert tree.rf.white == 5 and tree.status == "estimated"


async def test_optimistic_plug_reports_include_delay_in_cycle_and_rf(rig, radios, hass):
    create, manager, transitions = rig
    tree = await create(Model.PDT015, plug="one", plug_delay=1200)
    tree.rf = Estimate(False, Mode.STEADY_WHITE, 5, 8)
    hass.states.async_set("switch.one", "off")
    await hass.async_block_till_done()
    initial_off = tree.plug.since
    manager.clock.time += 7.4  # Enough without relay delay, insufficient with it.
    hass.states.async_set("switch.one", "on")
    await hass.async_block_till_done()
    assert tree.rf.power is None and tree.status == "unknown"
    assert tree.rf.white == 5 and tree.rf.color == 8
    await tree.operate("off")
    sent = []
    radios[0].sent = lambda _: sent.append(manager.clock.now())
    await tree.operate("on", Mode.FADING_COLOR)
    off_at, on_at = [t for _, _, t in transitions]
    assert on_at - off_at == pytest.approx(8.5)
    assert sent == [pytest.approx(on_at + 3)]
    assert initial_off < off_at and tree.status == "estimated"
