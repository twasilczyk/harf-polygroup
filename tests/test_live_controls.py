"""Power and brightness service interactions using the large supply's real timings."""

import asyncio
from unittest.mock import patch

import pytest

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


@pytest.mark.parametrize("source", ["slider", "turn_on"])
async def test_off_finishes_only_the_submitted_brightness_command(rig, radios, source):
    create, manager, transitions = rig
    tree = await create(Model.PDT015, plug="large")
    mode = Mode.STEADY_WHITE
    tree.rf = Estimate(True, mode, 2, 8)
    tree.brightness[mode].enabled = True
    started, release = asyncio.Event(), asyncio.Event()
    submitted = []

    async def send(command):
        submitted.append(manager.clock.now())
        started.set()
        await release.wait()

    adjust = tree.configure_brightness(mode, level=12) if source == "slider" else tree.operate("on")
    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            adjusting = asyncio.create_task(adjust)
            await started.wait()
            if source == "turn_on":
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
    tree.brightness[Mode.STEADY_COLOR].enabled = True
    waiting = asyncio.Event()
    send = tree.radio.send

    async def waiting_to_send(*args):
        waiting.set()
        return await send(*args)

    async with tree.radio.lock, asyncio.timeout(2):
        with patch.object(tree.radio, "send", waiting_to_send):
            adjust = asyncio.create_task(tree.configure_brightness(Mode.STEADY_COLOR, level=10))
            await waiting.wait()
            await tree.operate("off")
            await adjust
    assert not tree.plug.on and not radios[0].commands and tree.rf.color == 3


async def test_slider_replans_latest_target_after_inflight_command(rig, radios):
    create, _, _ = rig
    tree = await create(Model.PDT015)
    tree.rf = Estimate(True, Mode.STEADY_COLOR, 4, 3)
    tree.brightness[Mode.STEADY_COLOR].enabled = True
    started, release = asyncio.Event(), asyncio.Event()
    sent = []

    async def send(cmd):
        sent.append(cmd.get_raw_timings())
        started.set()
        await release.wait()

    with patch.object(radios[0], "async_send_command", send):
        async with asyncio.timeout(2):
            first = asyncio.create_task(tree.configure_brightness(Mode.STEADY_COLOR, level=13))
            await started.wait()
            latest = asyncio.create_task(tree.configure_brightness(Mode.STEADY_COLOR, level=2))
            await asyncio.sleep(0)
            release.set()
            await asyncio.gather(first, latest)
    assert sent == [
        list(encode(tree.model, c).pulses) for c in (Command.UP, Command.DOWN, Command.DOWN)
    ]
    assert tree.rf == Estimate(True, Mode.STEADY_COLOR, 4, 2)
