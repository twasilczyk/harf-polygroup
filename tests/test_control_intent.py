"""Observe light intent and receiver diagnostics during physical transitions."""

import asyncio
from itertools import groupby
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.native import DOMAIN, error
from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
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
                    manager.remote("OEM", tree.model, Command.MIXED)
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
