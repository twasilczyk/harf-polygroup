"""Observe light intent and receiver diagnostics during physical transitions."""

import asyncio
from itertools import groupby
from unittest.mock import patch

import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.native import DOMAIN, error
from custom_components.harf_polygroup.protocol import (
    Command,
    Mode,
    Model,
    Press,
    encode,
    repeat_period,
    repeat_slots,
)
from custom_components.harf_polygroup.state import Estimate


@pytest.fixture
async def control(hass, rig, radios):
    _, manager, transitions = rig
    hass.data[DOMAIN] = manager
    tx, rx = radios
    registry = er.async_get(hass)
    entries = []

    async def load(model, plug=None, *, delay=0, receiver=False):
        data = {"model": model, "transmitter": registry.async_get(tx.entity_id).id}
        if receiver:
            data["receiver"] = registry.async_get(rx.entity_id).id
        if plug:
            record = registry.async_get_or_create("switch", "test", plug, suggested_object_id=plug)
            hass.states.async_set(record.entity_id, "on")
            data.update(smart_plug=record.id, smart_plug_delay=delay)
        entry = MockConfigEntry(domain=DOMAIN, data=data)
        entry.add_to_hass(hass)
        entries.append(entry)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        entities = {
            record.unique_id.removeprefix(entry.entry_id + "_"): record.entity_id
            for record in er.async_entries_for_config_entry(registry, entry.entry_id)
        }
        return entry, entities

    yield load, tx, manager, transitions
    for entry in entries:
        if entry.state is ConfigEntryState.LOADED:
            assert await hass.config_entries.async_unload(entry.entry_id)


def establish(entry, power, mode):
    tree = entry.runtime_data
    tree.desired, tree.effect = power, mode
    tree.rf = Estimate(power, mode, 3, 9)
    tree.notify()
    return tree


async def call(hass, ids, service, **data):
    await hass.services.async_call(
        "light", service, {"entity_id": ids["light"], **data}, blocking=True
    )


def published(hass, ids):
    light = hass.states.get(ids["light"])
    return (
        light.state,
        light.attributes.get("effect"),
        hass.states.get(ids["rf_power"]).state,
        hass.states.get(ids["rf_mode"]).state,
    )


def track(hass, ids, observations):
    @callback
    def changed(event):
        state = event.data["new_state"]
        if state is not None:
            observations.append(state)

    return async_track_state_change_event(hass, [ids["light"]], changed)


@pytest.mark.parametrize("model", [Model.PDT002, Model.PDT005])
@pytest.mark.parametrize("start", list(Mode))
async def test_rf_off_never_returns_to_on_between_next_commands(hass, control, model, start):
    load, tx, _, _ = control
    entry, ids = await load(model)
    tree = establish(entry, True, start)
    observed, light_states = [], []
    stop = track(hass, ids, light_states)
    tx.sent = lambda _: observed.append(published(hass, ids))
    await call(hass, ids, "turn_off")
    await hass.async_block_till_done()
    stop()
    remaining = list(Mode)[list(Mode).index(start) :]
    assert observed == [("off", None, "on", mode) for mode in remaining]
    assert [state.state for state in light_states] == ["off"]
    assert [command.burst for command in tx.commands] == [encode(model, Command.NEXT)] * len(
        remaining
    )
    assert published(hass, ids) == ("off", None, "off", Mode.FADING_MIXED)
    assert tree.desired is False and tree.pending_control is None


@pytest.mark.parametrize(
    "model,initial,goal,physical",
    [
        (
            Model.PDT002,
            False,
            Mode.STEADY_COLOR,
            [(False, Mode.STEADY_WHITE), (True, Mode.STEADY_WHITE), (True, Mode.FADING_WHITE)],
        ),
        (
            Model.PDT005,
            True,
            Mode.FADING_COLOR,
            [(True, Mode.STEADY_WHITE), (True, Mode.FADING_WHITE), (True, Mode.STEADY_COLOR)],
        ),
        (Model.PDT015, True, Mode.STEADY_COLOR, [(True, Mode.STEADY_WHITE)]),
        (Model.PDT015, False, Mode.STEADY_WHITE, [(False, Mode.STEADY_WHITE)]),
    ],
)
async def test_on_and_effect_hold_target_without_showing_intermediate_brightness(
    hass, control, model, initial, goal, physical
):
    load, tx, _, _ = control
    entry, ids = await load(model)
    tree = establish(entry, initial, Mode.STEADY_WHITE)
    observed, modes = [], []

    def sent(_):
        observed.append(published(hass, ids))
        light = hass.states.get(ids["light"])
        modes.append(light.attributes["supported_color_modes"])
        assert light.attributes.get("brightness") is None
        assert tree.desired is initial and tree.effect == Mode.STEADY_WHITE

    tx.sent = sent
    await call(hass, ids, "turn_on", effect=goal)
    assert observed == [("on", goal, "on" if power else "off", mode) for power, mode in physical]
    assert modes == [["onoff"]] * len(physical)
    assert published(hass, ids) == ("on", goal, "on", goal)
    assert tree.pending_control is None and tree.effect == goal
    if model != Model.PDT005:
        assert hass.states.get(ids["light"]).attributes["brightness"] == (
            170 if goal == Mode.STEADY_COLOR else 43
        )
    if model == Model.PDT015:
        tx.sent = lambda _: observed.append(published(hass, ids))
        await call(hass, ids, "turn_off")
        assert observed[-1] == ("off", None, "on", goal)
        assert tx.commands[-1].burst == encode(model, Command.TOGGLE)


@pytest.mark.parametrize("first", ["on", "off"])
@pytest.mark.parametrize("toggle", [False, True])
async def test_rapid_controls_keep_latest_intent_across_older_completion(
    hass, control, first, toggle
):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT002)
    tree = establish(entry, first == "off", Mode.FADING_COLOR)
    second = "on" if first == "off" else "off"
    goal = Mode.STEADY_COLOR if first == "on" else Mode.FADING_COLOR
    blocked, release = asyncio.Event(), asyncio.Event()
    seen, sent = [], []
    stop = track(hass, ids, seen)
    original = tx.async_send_command

    async def send(command):
        sent.append(published(hass, ids))
        await original(command)
        if not blocked.is_set():
            blocked.set()
            await release.wait()

    latest = asyncio.Event()

    @callback
    def latest_state(event):
        if event.data["new_state"].state == second:
            latest.set()

    stop_latest = async_track_state_change_event(hass, [ids["light"]], latest_state)
    with patch.object(tx, "async_send_command", send):
        async with asyncio.timeout(2):
            old = asyncio.create_task(
                call(hass, ids, "turn_on", effect=goal)
                if first == "on"
                else call(hass, ids, "turn_off")
            )
            try:
                await blocked.wait()
                assert published(hass, ids)[0] == first
                assert tree.snapshot()["power"] == (first == "off")
                new = asyncio.create_task(call(hass, ids, "toggle" if toggle else f"turn_{second}"))
                await latest.wait()
                assert tree.pending_control.power == (second == "on")
                assert tree.pending_control.mode == goal
            finally:
                release.set()
            await asyncio.gather(old, new)
    stop_latest()
    stop()
    assert [power for power, _ in groupby(state.state for state in seen)] == [first, second]
    assert all(row[0] == second for row in sent[1:])
    assert len(tx.commands) == 6
    assert tree.pending_control is None
    assert published(hass, ids)[0] == second


async def test_queued_implicit_effect_uses_pending_selection(hass, control):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT002)
    tree = establish(entry, False, Mode.STEADY_WHITE)
    entered, release, accepted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original_send = tx.async_send_command
    original_prioritize = tree.group.prioritize_power

    async def send(command):
        await original_send(command)
        entered.set()
        await release.wait()

    def prioritize():
        original_prioritize()
        accepted.set()

    with patch.object(tx, "async_send_command", send):
        async with asyncio.timeout(2):
            first = asyncio.create_task(call(hass, ids, "turn_on", effect=Mode.FADING_COLOR))
            try:
                await entered.wait()
                with pytest.raises(HomeAssistantError) as exc:
                    await call(hass, ids, "turn_on", brightness=220)
                assert exc.value.translation_key == "brightness_fading"
                with patch.object(tree.group, "prioritize_power", prioritize):
                    second = asyncio.create_task(call(hass, ids, "turn_on"))
                    await accepted.wait()
                assert tree.pending_control.mode == Mode.FADING_COLOR
            finally:
                release.set()
            await asyncio.gather(first, second)
    assert len(tx.commands) == 4
    assert published(hass, ids) == ("on", Mode.FADING_COLOR, "on", Mode.FADING_COLOR)


@pytest.mark.parametrize("progress", [False, True])
async def test_transmitter_failure_reconciles_confirmed_progress(hass, control, progress):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT002)
    tree = establish(entry, True, Mode.STEADY_WHITE)
    original = tree.radio.send
    seen = []

    async def send(*args):
        seen.append(published(hass, ids))
        if not progress or tx.commands:
            raise error("transmitter_unusable")
        await original(*args)

    with patch.object(tree.radio, "send", send), pytest.raises(HomeAssistantError):
        await call(hass, ids, "turn_off")
    mode = Mode.FADING_WHITE if progress else Mode.STEADY_WHITE
    assert seen == [
        ("off", None, "on", m) for m in ([Mode.STEADY_WHITE, mode] if progress else [mode])
    ]
    assert published(hass, ids) == ("on", mode, "on", mode)
    assert hass.states.is_state(ids["sync_status"], "interrupted")
    assert tree.pending_control is None


async def test_ambiguous_rf_off_failure_reverts_to_assumed_state(hass, control):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT005)
    tree = establish(entry, True, Mode.FADING_MIXED)

    def fail(_):
        assert published(hass, ids) == ("off", None, "on", Mode.FADING_MIXED)
        raise HomeAssistantError("RF provider failed after submission")

    tx.sent = fail
    with pytest.raises(HomeAssistantError) as exc:
        await call(hass, ids, "turn_off")
    assert exc.value.translation_key == "rf_failed"
    assert tree.pending_control is tree.desired is None
    assert hass.states.get(ids["light"]).attributes["assumed_state"] is True
    assert hass.states.is_state(ids["rf_power"], "unknown")
    assert hass.states.is_state(ids["sync_status"], "interrupted")


async def test_fresh_rf_only_tree_keeps_assumed_state_on_invalid_request(hass, control):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT005)
    tree = entry.runtime_data
    before = hass.states.get(ids["light"])
    assert before.attributes["assumed_state"] is True
    events = []
    stop = track(hass, ids, events)
    with pytest.raises(HomeAssistantError) as exc:
        await call(hass, ids, "turn_on", effect=Mode.FADING_COLOR)
    assert exc.value.translation_key == "sync_required"
    await hass.async_block_till_done()
    stop()
    assert not events and not tx.commands
    assert tree.pending_control is tree.desired is None and tree.rf == Estimate()
    assert hass.states.is_state(ids["sync_status"], "unknown")


async def test_plug_transitions_keep_intent_until_reported(hass, control):
    load, tx, manager, _ = control
    entry, ids = await load(Model.PDT015, "plug", delay=1200)
    tree = establish(entry, True, Mode.STEADY_WHITE)
    reported = asyncio.Queue()

    async def switch(request):
        power = "on" if request.service == "turn_on" else "off"
        confirm = asyncio.Event()
        reported.put_nowait((power, confirm))
        await confirm.wait()
        hass.states.async_set("switch.plug", power)

    hass.services.async_register("switch", "turn_on", switch)
    hass.services.async_register("switch", "turn_off", switch)
    timeline = []
    stop = track(hass, ids, timeline)
    async with asyncio.timeout(2):
        off = asyncio.create_task(call(hass, ids, "turn_off"))
        power, confirm = await reported.get()
        try:
            assert power == "off"
            assert published(hass, ids) == ("off", None, "on", Mode.STEADY_WHITE)
            assert hass.states.is_state(ids["supply_power"], "on")
            assert tree.desired is True and not off.done()
        finally:
            confirm.set()
        await off
        off_at = tree.plug.since
        on = asyncio.create_task(call(hass, ids, "turn_on"))
        power, confirm = await reported.get()
        try:
            assert power == "on" and manager.clock.now() == pytest.approx(off_at + 1.2)
            assert published(hass, ids) == ("on", Mode.STEADY_WHITE, "on", Mode.STEADY_WHITE)
            assert hass.states.is_state(ids["supply_power"], "off")
            assert tree.desired is False and not on.done()
        finally:
            confirm.set()
        await on
    stop()
    assert not tx.commands and hass.states.is_state(ids["supply_power"], "on")
    assert [power for power, _ in groupby(state.state for state in timeline)] == ["off", "on"]


@pytest.mark.parametrize("override", ["remote", "plug"])
async def test_external_override_reconciles_active_and_queued_intent(hass, control, override):
    load, tx, manager, _ = control
    entry, ids = await load(Model.PDT015, "plug" if override == "plug" else None)
    tree = establish(entry, True, Mode.STEADY_WHITE)
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = tx.async_send_command
    prioritize = tree.group.prioritize_power

    async def send(command):
        await original(command)
        entered.set()
        await release.wait()

    def request():
        prioritize()
        queued.set()

    with patch.object(tx, "async_send_command", send):
        async with asyncio.timeout(2):
            first = asyncio.create_task(call(hass, ids, "turn_on", effect=Mode.STEADY_COLOR))
            try:
                await entered.wait()
                with patch.object(tree.group, "prioritize_power", request):
                    second = asyncio.create_task(
                        call(hass, ids, "turn_on", effect=Mode.FADING_COLOR)
                    )
                    await queued.wait()
                assert published(hass, ids) == ("on", Mode.FADING_COLOR, "on", Mode.STEADY_WHITE)
                if override == "remote":
                    manager.remote("OEM", Press(tree.model, Command.MIXED, manager.clock.now()))
                else:
                    hass.states.async_set("switch.plug", "off")
                await asyncio.sleep(0)
                assert tree.pending_control is None
                assert published(hass, ids)[:2] != ("on", Mode.FADING_COLOR)
            finally:
                release.set()
            results = await asyncio.gather(first, second, return_exceptions=True)
    assert all(isinstance(result, HomeAssistantError) for result in results)
    assert len(tx.commands) == 1 and hass.states.is_state(ids["sync_status"], "interrupted")
    if override == "plug":
        assert hass.states.is_state(ids["light"], "off")
    else:
        assert hass.states.is_state(ids["light"], "on")
    assert hass.states.is_state(ids["rf_mode"], "unknown")


@pytest.mark.parametrize("external", [False, True])
async def test_isolated_sibling_keeps_new_intent_without_changing_restoration(
    hass, control, external
):
    load, tx, _, transitions = control
    primary, first_ids = await load(Model.PDT015, "primary")
    other, other_ids = await load(Model.PDT015, "other")
    first_tree = establish(primary, True, Mode.STEADY_WHITE)
    other_tree = establish(other, True, Mode.STEADY_WHITE)
    entered, release, queued = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = tx.async_send_command
    prioritize = first_tree.group.prioritize_power

    async def send(command):
        await original(command)
        entered.set()
        await release.wait()

    def request():
        prioritize()
        queued.set()

    with patch.object(tx, "async_send_command", send):
        async with asyncio.timeout(2):
            first = asyncio.create_task(call(hass, first_ids, "turn_on", effect=Mode.STEADY_COLOR))
            try:
                await entered.wait()
                assert hass.states.is_state(other_ids["supply_power"], "off")
                assert hass.states.is_state(other_ids["light"], "on")
                with patch.object(first_tree.group, "prioritize_power", request):
                    second = asyncio.create_task(call(hass, other_ids, "turn_off"))
                    await queued.wait()
                assert other_tree.desired is True and other_tree.pending_control.power is False
                assert hass.states.is_state(other_ids["light"], "off")
                if external:
                    hass.states.async_set("switch.primary", "off")
                    await asyncio.sleep(0)
                    assert other_tree.pending_control.power is False
            finally:
                release.set()
            first_result, second_result = await asyncio.gather(
                first, second, return_exceptions=True
            )
    assert isinstance(first_result, HomeAssistantError) if external else first_result is None
    assert second_result is None
    assert [(plug, state) for plug, state, _ in transitions] == [
        ("switch.other", "off"),
        ("switch.other", "on"),
        ("switch.other", "off"),
    ]
    assert len(tx.commands) == 1
    assert other_tree.pending_control is None and hass.states.is_state(other_ids["light"], "off")


async def test_brightness_preemption_has_already_published_new_power(hass, control):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT015)
    tree = establish(entry, True, Mode.STEADY_WHITE)
    entered, release, preempted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = tx.async_send_command
    prioritize = tree._prioritize_control

    async def send(command):
        await original(command)
        if command.burst == encode(tree.model, Command.UP):
            entered.set()
            await release.wait()

    def request():
        assert hass.states.is_state(ids["light"], "off")
        assert tree.pending_brightness is not None
        prioritize()
        preempted.set()

    with patch.object(tx, "async_send_command", send):
        async with asyncio.timeout(2):
            await call(hass, ids, "turn_on", brightness=220)
            await entered.wait()
            try:
                assert hass.states.get(ids["light"]).attributes["brightness"] == 213
                assert hass.states.is_state(ids["rf_white"], "3")
                with patch.object(tree, "_prioritize_control", request):
                    off = asyncio.create_task(call(hass, ids, "turn_off"))
                    await preempted.wait()
            finally:
                release.set()
            await off
    assert [command.burst for command in tx.commands] == [
        encode(tree.model, command) for command in (Command.UP, Command.TOGGLE)
    ]
    assert hass.states.is_state(ids["light"], "off") and hass.states.is_state(ids["rf_white"], "4")
    assert tree.pending_control is tree.pending_brightness is None


@pytest.mark.parametrize("lifecycle", ["cancel", "reload"])
async def test_unfinished_control_is_cleared_after_joining_rf(hass, control, lifecycle):
    load, tx, _, _ = control
    entry, ids = await load(Model.PDT002)
    tree = establish(entry, True, Mode.STEADY_WHITE)
    entered, release, closing = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = tx.async_send_command
    begin_close = tree.begin_close

    async def send(command):
        await original(command)
        entered.set()
        await release.wait()

    def close():
        begin_close()
        closing.set()

    with patch.object(tx, "async_send_command", send), patch.object(tree, "begin_close", close):
        async with asyncio.timeout(2):
            off = asyncio.create_task(call(hass, ids, "turn_off"))
            try:
                await entered.wait()
                assert hass.states.is_state(ids["light"], "off") and tree.desired
                assert (
                    tree.snapshot()["power"] is True
                    and tree.snapshot()["mode"] == Mode.STEADY_WHITE
                )
                if lifecycle == "reload":
                    reload_entry = asyncio.create_task(
                        hass.config_entries.async_reload(entry.entry_id)
                    )
                    await closing.wait()
                    assert tree.pending_control is None and not reload_entry.done()
                else:
                    off.cancel()
                    await asyncio.sleep(0)
                assert not off.done()
            finally:
                release.set()
            if lifecycle == "reload":
                with pytest.raises(HomeAssistantError):
                    await off
                assert await reload_entry
            else:
                with pytest.raises(asyncio.CancelledError):
                    await off
    assert len(tx.commands) == 1 and tree.pending_control is None
    assert hass.states.is_state(ids["light"], "on")
    if lifecycle == "reload":
        saved = await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_load()
        assert saved["power"] is True and saved["mode"] == Mode.STEADY_WHITE
        assert "pending_control" not in saved and entry.runtime_data.pending_control is None


@pytest.mark.parametrize(
    "mode,brightness,interrupt",
    [
        (Mode.STEADY_WHITE, 3, None),
        (Mode.STEADY_WHITE, None, None),
        (Mode.FADING_WHITE, 3, None),
        (Mode.STEADY_WHITE, 3, "external"),
        (Mode.STEADY_WHITE, 3, "cancel"),
        (Mode.STEADY_WHITE, 3, "unload"),
        (Mode.STEADY_WHITE, 3, "brightness"),
    ],
)
async def test_isolated_sibling_preserves_eligible_brightness_and_status(
    hass, control, mode, brightness, interrupt
):
    load, tx, _, transitions = control
    entry, target = await load(Model.PDT015, "target")
    other, sibling = await load(Model.PDT015, "sibling")
    tree = establish(entry, True, Mode.STEADY_WHITE)
    isolated = establish(other, True, mode)
    isolated.rf.white = brightness
    isolated.notify()
    entered, release, notified = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = tx.async_send_command

    async def send(command):
        await original(command)
        if not entered.is_set():
            entered.set()
            await release.wait()

    original_prioritize = tree.group.prioritize_power
    original_close = tree.begin_close

    def prioritize():
        original_prioritize()
        notified.set()

    def begin_close():
        original_close()
        notified.set()

    def check_light(expected, *, supply):
        light = hass.states.get(sibling["light"])
        dimmable = mode == Mode.STEADY_WHITE
        color_mode = "brightness" if dimmable else "onoff"
        assert light.state == "on" and light.attributes.get("effect") == mode
        assert light.attributes["supported_color_modes"] == [color_mode]
        assert light.attributes["color_mode"] == color_mode
        assert light.attributes.get("brightness") == expected
        assert hass.states.is_state(sibling["supply_power"], supply)
        assert hass.states.is_state(
            sibling["sync_status"],
            "brightness_unknown" if dimmable and expected is None else "estimated",
        )

    expected = 43 if mode == Mode.STEADY_WHITE and brightness is not None else None
    check_light(expected, supply="on")
    with patch.object(tx, "async_send_command", send):
        async with asyncio.timeout(2):
            active = asyncio.create_task(call(hass, target, "turn_on", effect=Mode.STEADY_COLOR))
            try:
                await entered.wait()
                check_light(expected, supply="off")
                if interrupt == "external":
                    await hass.services.async_call(
                        "switch", "turn_off", {"entity_id": "switch.sibling"}, blocking=True
                    )
                    assert hass.states.is_state(sibling["light"], "off")
                    assert hass.states.get(sibling["light"]).attributes[
                        "supported_color_modes"
                    ] == ["onoff"]
                elif interrupt == "cancel":
                    active.cancel()
                    await asyncio.sleep(0)
                    check_light(expected, supply="off")
                elif interrupt == "unload":
                    with patch.object(tree, "begin_close", begin_close):
                        change = asyncio.create_task(
                            hass.config_entries.async_unload(entry.entry_id)
                        )
                        await notified.wait()
                    check_light(expected, supply="off")
                elif interrupt == "brightness":
                    with patch.object(tree.group, "prioritize_power", prioritize):
                        change = asyncio.create_task(call(hass, sibling, "turn_on", brightness=64))
                        await notified.wait()
                    check_light(expected, supply="off")
                    assert len(tx.commands) == 1
            finally:
                release.set()
            result = (await asyncio.gather(active, return_exceptions=True))[0]
            if interrupt in ("unload", "brightness"):
                await change
    await hass.async_block_till_done(wait_background_tasks=True)
    assert isolated.isolated_by is None
    if interrupt == "external":
        assert isinstance(result, HomeAssistantError)
        assert hass.states.is_state(sibling["supply_power"], "off")
        assert hass.states.is_state(sibling["light"], "off")
    else:
        if interrupt == "cancel":
            assert isinstance(result, asyncio.CancelledError)
        elif interrupt == "unload":
            assert isinstance(result, HomeAssistantError)
        else:
            assert result is None
        check_light(65 if interrupt == "brightness" else expected, supply="on")
    if interrupt == "brightness":
        assert hass.states.is_state(sibling["rf_white"], "4")
        assert [command.burst for command in tx.commands] == [
            encode(tree.model, command) for command in (Command.COLOR, Command.UP)
        ]
        assert [state for plug, state, _ in transitions if plug == "switch.sibling"] == [
            "off",
            "on",
        ]


@pytest.mark.parametrize(
    "failure", ["before", "after", "timeout", "unavailable", "both", "cancelled"]
)
async def test_restore_failure_reconciles_only_the_affected_sibling(hass, control, failure):
    load, tx, _, _ = control
    entry, target = await load(Model.PDT015, "target")
    third, unaffected = await load(Model.PDT015, "third")
    other, sibling = await load(Model.PDT015, "sibling")
    tree = establish(entry, True, Mode.STEADY_WHITE)
    isolated = establish(other, True, Mode.STEADY_WHITE)
    establish(third, True, Mode.STEADY_WHITE)
    original_set, timeout = isolated.plug.set, asyncio.timeout
    attempts, timers = [], []

    def capture_timeout(delay):
        timer = timeout(delay)
        timers.append(timer)
        return timer

    async def set_supply(on):
        if on and failure in ("before", "both", "cancelled"):
            attempts.append("switch.sibling")
            if failure == "cancelled":
                raise asyncio.CancelledError
            raise error("plug_unavailable")
        await original_set(on)

    async def turn_on(request):
        plug = request.data["entity_id"]
        attempts.append(plug)
        if plug == "switch.sibling":
            if failure == "timeout":
                timers[-1].reschedule(hass.loop.time())
                return
            if failure == "unavailable":
                hass.states.async_set(plug, "unavailable")
                return
        hass.states.async_set(plug, "on")
        if plug == "switch.sibling" and failure == "after":
            raise HomeAssistantError("Provider raised after switching on")

    def reject_rf(_):
        if failure == "both":
            raise HomeAssistantError("Native transmission failed")

    hass.services.async_register("switch", "turn_on", turn_on)
    tx.sent = reject_rf
    with (
        patch.object(isolated.plug, "set", set_supply),
        patch.object(asyncio, "timeout", capture_timeout),
        pytest.raises(
            asyncio.CancelledError if failure == "cancelled" else HomeAssistantError
        ) as exc,
    ):
        await call(hass, target, "turn_on", effect=Mode.STEADY_COLOR)
    await hass.async_block_till_done()
    assert attempts == ["switch.sibling", "switch.third"]
    assert hass.states.is_state(unaffected["supply_power"], "on")
    assert hass.states.is_state(unaffected["light"], "on")
    assert hass.states.is_state(unaffected["sync_status"], "estimated")
    assert isolated.isolated_by is None
    assert hass.states.is_state(sibling["sync_status"], "interrupted")
    if failure == "both":
        assert exc.value.translation_key == "rf_failed"
        assert "restoration also failed" in exc.value.__notes__[0]
        assert tree.rf.mode is None
    else:
        if failure != "cancelled":
            assert exc.value.translation_key == "restore_failed"
        assert tree.rf.mode == Mode.STEADY_COLOR and tree.effect == Mode.STEADY_COLOR
    if failure == "unavailable":
        assert hass.states.is_state(sibling["light"], "unavailable")
        assert hass.states.is_state(sibling["supply_power"], "unknown")
        assert isolated.desired is None and isolated.rf == Estimate()
    else:
        supply = "on" if failure == "after" else "off"
        assert hass.states.is_state(sibling["light"], supply)
        assert hass.states.is_state(sibling["supply_power"], supply)
        assert hass.states.is_state(sibling["rf_power"], "on")
        assert hass.states.is_state(sibling["rf_white"], "3")
    if failure == "timeout":
        assert exc.value.__cause__.translation_key == "plug_timeout"
    if failure == "before":
        assert await hass.config_entries.async_reload(other.entry_id)
        await hass.async_block_till_done()
        assert hass.states.is_state(sibling["light"], "off")
        assert hass.states.is_state(sibling["rf_power"], "on")
        assert hass.states.is_state(sibling["sync_status"], "restored")
        assert attempts == ["switch.sibling", "switch.third"]


async def test_failed_restoration_preserves_queued_explicit_recovery(hass, control):
    load, tx, _, _ = control
    entry, target = await load(Model.PDT015, "target")
    other, sibling = await load(Model.PDT015, "sibling")
    tree = establish(entry, True, Mode.STEADY_WHITE)
    isolated = establish(other, True, Mode.STEADY_WHITE)
    entered, release, queued, recovery, confirm = (asyncio.Event() for _ in range(5))
    original_send = tx.async_send_command
    original_set = isolated.plug.set
    original_prioritize = tree.group.prioritize_power
    attempts = 0

    async def send(command):
        await original_send(command)
        if not entered.is_set():
            entered.set()
            await release.wait()

    async def set_supply(on):
        nonlocal attempts
        if on:
            attempts += 1
            if attempts == 1:
                raise error("plug_unavailable")
            recovery.set()
            await confirm.wait()
        await original_set(on)

    def prioritize():
        original_prioritize()
        queued.set()

    with (
        patch.object(tx, "async_send_command", send),
        patch.object(isolated.plug, "set", set_supply),
    ):
        async with asyncio.timeout(2):
            primary = asyncio.create_task(call(hass, target, "turn_on", effect=Mode.STEADY_COLOR))
            try:
                await entered.wait()
                with patch.object(tree.group, "prioritize_power", prioritize):
                    explicit = asyncio.create_task(call(hass, sibling, "turn_on"))
                    await queued.wait()
            finally:
                release.set()
            try:
                await recovery.wait()
                assert isolated.desired is False and isolated.pending_control.power is True
                assert hass.states.is_state(sibling["light"], "on")
                assert hass.states.is_state(sibling["supply_power"], "off")
                assert hass.states.is_state(sibling["sync_status"], "interrupted")
            finally:
                confirm.set()
            with pytest.raises(HomeAssistantError) as exc:
                await primary
            assert exc.value.translation_key == "restore_failed"
            await explicit
    assert attempts == 2 and len(tx.commands) == 1
    assert isolated.desired is True and isolated.pending_control is isolated.isolated_by is None
    assert hass.states.is_state(sibling["supply_power"], "on")
    assert hass.states.is_state(sibling["sync_status"], "estimated")


async def test_external_off_while_waiting_to_restore_sibling(hass, control):
    load, _, manager, transitions = control
    primary, target = await load(Model.PDT015, "target")
    other, sibling = await load(Model.PDT015, "sibling")
    establish(primary, True, Mode.STEADY_WHITE)
    isolated = establish(other, True, Mode.STEADY_WHITE)
    waiting, release = asyncio.Event(), asyncio.Event()
    original = manager.clock.until

    async def until(deadline):
        if isolated.plug.on is False and deadline == isolated.plug.deadline(isolated.supply.reset):
            waiting.set()
            await release.wait()
        await original(deadline)

    with patch.object(manager.clock, "until", until):
        async with asyncio.timeout(2):
            task = asyncio.create_task(call(hass, target, "turn_on", effect=Mode.STEADY_COLOR))
            try:
                await waiting.wait()
                await hass.services.async_call(
                    "switch", "turn_off", {"entity_id": "switch.sibling"}, blocking=True
                )
                assert hass.states.is_state(sibling["light"], "off")
                assert isolated.isolated_by is None
            finally:
                release.set()
            with pytest.raises(HomeAssistantError) as exc:
                await task
            assert exc.value.translation_key == "interrupted"
    assert [state for plug, state, _ in transitions if plug == "switch.sibling"] == ["off", "off"]
    assert hass.states.is_state(sibling["rf_power"], "on")
    assert hass.states.is_state(sibling["sync_status"], "estimated")


@pytest.mark.parametrize("model", list(Model))
async def test_dropped_native_repeats_publish_one_receiver_change(
    hass, control, radios, captured_frames, model
):
    load, tx, manager, _ = control
    entry, ids = await load(model, receiver=True)
    tree = establish(entry, True, Mode.STEADY_WHITE)
    command = {Model.PDT015: Command.TOGGLE, Model.PDT002: Command.DOWN}.get(model, Command.NEXT)
    frame = captured_frames.get(model) or (*encode(model, command).pulses[:67], -10000)
    start = manager.clock.now()
    period = repeat_period(model)
    revision = tree.group.revision
    for slot in (0, 3, repeat_slots(model) - 1):
        manager.clock.time = start + slot * period
        radios[1].emit(RadioFrequencyReceivedSignal(list(frame)))
        assert tree.group.revision == revision + 1
        if model == Model.PDT015:
            assert published(hass, ids) == ("off", None, "off", Mode.STEADY_WHITE)
        elif model == Model.PDT002:
            assert hass.states.is_state(ids["rf_white"], "2")
            assert hass.states.is_state(ids["rf_color"], "9")
        else:
            assert published(hass, ids) == ("on", Mode.FADING_WHITE, "on", Mode.FADING_WHITE)
    assert not tx.commands


async def test_reloading_only_rx_listener_mid_press_does_not_replay_repeat(
    hass, control, radios, captured_frames
):
    load, tx, manager, _ = control
    model = Model.PDT002
    entry, ids = await load(model, "target")
    listener, _ = await load(model, "listener", receiver=True)
    hass.states.async_set("switch.listener", "off")
    await hass.async_block_till_done()
    manager.clock.time += 2
    tree = establish(entry, True, Mode.STEADY_WHITE)
    frame = RadioFrequencyReceivedSignal(list(captured_frames[model]))
    radios[1].emit(frame)
    revision = tree.group.revision
    assert hass.states.is_state(ids["rf_white"], "2")
    assert await hass.config_entries.async_reload(listener.entry_id)
    await hass.async_block_till_done()
    manager.clock.time += 2 * repeat_period(model)
    radios[1].emit(frame)
    assert tree.group.revision == revision
    assert hass.states.is_state(ids["rf_white"], "2") and not tx.commands
