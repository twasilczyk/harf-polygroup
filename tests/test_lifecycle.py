"""Exercise configuration, platform services and registry identity through HA."""

import asyncio
from contextlib import nullcontext
from itertools import product
from unittest.mock import patch

import probatio
import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    SOURCE_USER,
    ConfigEntryDisabler,
    ConfigEntryState,
)
from homeassistant.const import EVENT_CALL_SERVICE, EVENT_HOMEASSISTANT_FINAL_WRITE
from homeassistant.core import callback
from homeassistant.data_entry_flow import EVENT_DATA_ENTRY_FLOW_PROGRESSED, FlowResultType
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.config import conflict
from custom_components.harf_polygroup.native import DOMAIN
from custom_components.harf_polygroup.profiles import DEFAULT_SUPPLY
from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
from custom_components.harf_polygroup.state import Estimate


def form_fields(result):
    return {
        field["name"]: field
        for field in probatio.to_field_list(
            result["data_schema"], custom_serializer=cv.custom_serializer
        )
    }


@pytest.mark.parametrize("model", list(Model))
async def test_inventory_passive_reload_and_reconfigure(hass, hass_storage, radios, model):
    tx, _ = radios
    registry = er.async_get(hass)
    plug = registry.async_get_or_create("switch", "test", "one", suggested_object_id="one")
    hass.states.async_set(plug.entity_id, "off")
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    fid = result["flow_id"]
    assert result["data_schema"].schema["transmitter"].config["include_entities"] == [tx.entity_id]
    assert (await flow.async_configure(fid, {"transmitter": tx.entity_id}))["step_id"] == "model"
    assert (await flow.async_configure(fid, {"model": model}))["step_id"] == "power"
    result = await flow.async_configure(fid, {"smart_plug": plug.entity_id})
    assert next(iter(result["data_schema"].schema)).default() == DEFAULT_SUPPLY[model]
    assert set(form_fields(result)) == {"power_supply"}
    entry = (await flow.async_configure(fid, {"power_supply": "xlarge"}))["result"]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["smart_plug"] == plug.id
    assert entry.runtime_data.plug.delay_ms == 0

    def entities():
        return {
            e.unique_id.removeprefix(entry.entry_id + "_"): e.entity_id
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        }

    initial = entities()
    device_id = registry.async_get(initial["light"]).device_id
    expected = {
        "manual",
        "automatic",
        "light",
        "rf_power",
        "supply_power",
        "smart_plug_delay",
        "rf_mode",
        "sync_status",
    }
    dimming = {"rf_white", "rf_color"}
    assert initial.keys() == (expected | (dimming if model != Model.PDT005 else set()))
    assert hass.states.get(initial["light"]).attributes["friendly_name"] == "Christmas tree"
    delay = initial["smart_plug_delay"]
    delay_record = registry.async_get(delay)
    assert delay_record.translation_key == "smart_plug_delay"
    assert delay_record.entity_category == "config"
    assert delay_record.disabled_by is er.RegistryEntryDisabler.INTEGRATION
    assert hass.states.get(delay) is None
    registry.async_update_entity(delay, disabled_by=None)
    tree = entry.runtime_data
    tree.effect = Mode.FADING_COLOR
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 2, 4)
    tree.notify()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.effect == Mode.FADING_COLOR
    assert hass.states.is_state(initial["rf_power"], "unknown")
    assert entities() == initial
    if model != Model.PDT005:
        assert all(hass.states.is_state(initial[key], "unknown") for key in dimming)
    assert registry.async_get(delay).disabled_by is None
    state = hass.states.get(delay)
    assert float(state.state) == 0
    assert {
        key: state.attributes[key] for key in ("min", "max", "step", "mode", "unit_of_measurement")
    } == {
        "min": 0,
        "max": 10000,
        "step": 100,
        "mode": "box",
        "unit_of_measurement": "ms",
    }

    async def open_form():
        return await flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )

    result = await open_form()
    fields = form_fields(result)
    assert set(fields) == {"transmitter", "receiver", "smart_plug", "power_supply"}
    assert fields["transmitter"]["description"]["suggested_value"] == tx.entity_id
    assert fields["smart_plug"]["description"]["suggested_value"] == plug.entity_id
    assert fields["power_supply"]["default"] == "xlarge"
    tree = entry.runtime_data
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call(
            "number", "set_value", {"entity_id": delay, "value": 50}, blocking=True
        )
    assert err.value.translation_key == "invalid_smart_plug_delay"
    await hass.services.async_call(
        "number", "set_value", {"entity_id": delay, "value": 900}, blocking=True
    )
    assert entry.runtime_data is tree
    assert entry.data["smart_plug_delay"] == tree.plug.delay_ms == 900
    assert float(hass.states.get(delay).state) == 900

    result = await flow.async_configure(
        result["flow_id"],
        {"transmitter": tx.entity_id, "smart_plug": plug.entity_id, "power_supply": "large"},
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.runtime_data.plug.delay_ms == 900 and entry.data["power_supply"] == "large"
    assert entities() == initial
    assert registry.async_get(initial["light"]).device_id == device_id
    hass.bus.async_fire(EVENT_HOMEASSISTANT_FINAL_WRITE)
    await hass.async_block_till_done()
    saved_entry = next(
        stored
        for stored in hass_storage["core.config_entries"]["data"]["entries"]
        if stored["entry_id"] == entry.entry_id
    )
    assert saved_entry["data"]["smart_plug_delay"] == 900
    # Restart the controller with the saved configuration.
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.data.pop(DOMAIN)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.plug.delay_ms == 900
    assert float(hass.states.get(delay).state) == 900

    result = await open_form()
    replacement = registry.async_get_or_create("switch", "test", "replacement")
    hass.states.async_set(replacement.entity_id, "off")
    result = await flow.async_configure(
        result["flow_id"],
        {
            "transmitter": tx.entity_id,
            "smart_plug": replacement.entity_id,
        },
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert "smart_plug_delay" not in entry.data
    assert entry.runtime_data.plug.delay_ms == 0 and entities() == initial

    result = await open_form()
    result = await flow.async_configure(result["flow_id"], {"transmitter": tx.entity_id})
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert not {"smart_plug", "power_supply", "smart_plug_delay"} & entry.data.keys()
    assert entities() == {
        k: v
        for k, v in initial.items()
        if k not in ("automatic", "supply_power", "smart_plug_delay")
    }
    assert registry.async_get(delay) is None
    result = await open_form()
    result = await flow.async_configure(
        result["flow_id"],
        {
            "transmitter": tx.entity_id,
            "smart_plug": plug.entity_id,
        },
    )
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    # HA restores the user's enabled setting when the same unique ID returns.
    assert entities()["smart_plug_delay"] == delay
    assert registry.async_get(delay).disabled_by is None
    assert float(hass.states.get(delay).state) == 0
    assert not tx.commands and hass.states.is_state(plug.entity_id, "off")
    await hass.config_entries.async_remove(entry.entry_id)
    assert await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_load() is None


def emit_remote(rx, model, command):
    frame = list(encode(model, command).pulses[:67])
    if model == Model.PDT002:
        frame[0] = 12400
    elif model == Model.PDT005:
        frame = [560, -20700, *frame]
    for fragment in (frame[:14], [*frame[14:], -10000]):
        rx.emit(RadioFrequencyReceivedSignal(fragment))


def native_press(model, captured_frames):
    if model == Model.PDT015:
        return [[*encode(model, Command.TOGGLE).pulses[:67], -10000]] * 5
    callbacks = [list(captured_frames[model])] * 6
    if model == Model.PDT005:
        return [[555, -10000], *callbacks, list(captured_frames["pdt005_incomplete"])]
    return callbacks


@pytest.mark.parametrize("outcome", [*Model, "timeout", "unavailable", "subscribe_failure"])
async def test_remote_learning_progresses_and_notifies_automatically(
    hass, radios, outcome, captured_frames
):
    tx, rx = radios
    flow = hass.config_entries.flow
    fid = (await flow.async_init(DOMAIN, context={"source": SOURCE_USER}))["flow_id"]
    events = []
    progressed = asyncio.Event()

    @callback
    def record_progress(event):
        events.append(event.data)
        progressed.set()

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESSED, record_progress)
    if outcome == "unavailable":
        rx._attr_available = False
        rx.async_write_ha_state()
    subscribe = (
        patch(
            "custom_components.harf_polygroup.native.async_subscribe_receiver",
            side_effect=HomeAssistantError("Receiver unavailable"),
        )
        if outcome == "subscribe_failure"
        else nullcontext()
    )
    with (
        subscribe,
        patch(
            "custom_components.harf_polygroup.config_flow.LEARN_TIMEOUT",
            0 if outcome == "timeout" else 30,
        ),
    ):
        result = await flow.async_configure(
            fid, {"transmitter": tx.entity_id, "receiver": rx.entity_id}
        )
        assert result["type"] == FlowResultType.SHOW_PROGRESS and result["step_id"] == "learn"
        await asyncio.sleep(0)
        if isinstance(outcome, Model):
            for pulses in native_press(outcome, captured_frames):
                rx.emit(RadioFrequencyReceivedSignal(pulses))
        async with asyncio.timeout(2):
            await progressed.wait()
    # HA transitions to progress_done on completion and notifies the client to
    # fetch the next form. Check both before simulating that client fetch.
    assert flow.async_get(fid)["step_id"] == ("power" if isinstance(outcome, Model) else "retry")
    assert events == [{"handler": DOMAIN, "flow_id": fid, "refresh": True}]
    result = await flow.async_configure(fid)
    if not isinstance(outcome, Model):
        assert result["step_id"] == "retry" and set(result["menu_options"]) == {"learn", "model"}
        result = await flow.async_configure(fid, {"next_step_id": "model"})
        result = await flow.async_configure(fid, {"model": Model.PDT002})
    assert result["step_id"] == "power"
    entry = (await flow.async_configure(fid, {}))["result"]
    await hass.async_block_till_done()
    model = outcome if isinstance(outcome, Model) else Model.PDT002
    assert entry.data["model"] == model
    if isinstance(outcome, Model):
        tree = entry.runtime_data
        if model == Model.PDT002:
            tree.rf = Estimate(True, Mode.STEADY_WHITE, 7, 9)
        else:
            tree.rf = Estimate(False, Mode.STEADY_WHITE)
        revision = tree.group.revision
        now = tree.clock.now()
        period = 0.091 if model == Model.PDT015 else 0.126
        with patch.object(tree.clock, "now", side_effect=lambda: now):
            for pulses in native_press(model, captured_frames):
                rx.emit(RadioFrequencyReceivedSignal(pulses))
                now += period
        assert tree.group.revision == revision + 1
        if model == Model.PDT002:
            assert tree.rf == Estimate(True, Mode.STEADY_WHITE, 6, 9)
        else:
            assert tree.rf.power and tree.desired and tree.rf.mode == Mode.STEADY_WHITE
    assert not tx.commands


async def add_pdt005(hass, radios, plug, *, learn):
    tx, rx = radios
    flow = hass.config_entries.flow
    fid = (await flow.async_init(DOMAIN, context={"source": SOURCE_USER}))["flow_id"]
    fields = {"transmitter": tx.entity_id}
    if learn:
        fields["receiver"] = rx.entity_id
    result = await flow.async_configure(fid, fields)
    if learn:
        assert result["step_id"] == "learn"
        await asyncio.sleep(0)
        emit_remote(rx, Model.PDT005, Command.NEXT)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert (await flow.async_configure(fid))["step_id"] == "power"
    else:
        assert result["step_id"] == "model"
        await flow.async_configure(fid, {"model": Model.PDT005})
    assert (await flow.async_configure(fid, {"smart_plug": plug}))["step_id"] == "supply"
    entry = (await flow.async_configure(fid, {"power_supply": "small"}))["result"]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    return entry


def assert_fresh_tree(hass, entry, supply):
    tree = entry.runtime_data
    assert tree.desired is None and tree.rf == Estimate() and tree.status == "unknown"
    registry = er.async_get(hass)
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    sensor = registry.async_get_entity_id("binary_sensor", DOMAIN, f"{entry.entry_id}_supply_power")
    assert hass.states.is_state(sensor, supply)
    assert hass.states.get(light).attributes["assumed_state"] is True
    return hass.states.get(light)


@pytest.mark.parametrize(
    "first_supply,second_supply,learn", list(product(("on", "off"), ("on", "off"), (False, True)))
)
async def test_adding_shared_pdt005_keeps_both_fresh_trees_unknown(
    hass, radios, first_supply, second_supply, learn
):
    registry = er.async_get(hass)
    switch_calls = []
    hass.bus.async_listen(
        EVENT_CALL_SERVICE,
        lambda event: switch_calls.append(event.data) if event.data["domain"] == "switch" else None,
    )
    one = registry.async_get_or_create("switch", "test", "one")
    two = registry.async_get_or_create("switch", "test", "two")
    hass.states.async_set(one.entity_id, first_supply)
    hass.states.async_set(two.entity_id, second_supply)
    first = await add_pdt005(hass, radios, one.entity_id, learn=learn)
    before = assert_fresh_tree(hass, first, first_supply)
    # Keep the safe-off evidence stable during setup. For a powered first tree,
    # NEXT can be heard but cannot establish an unknown cycle position.
    first.runtime_data.plug.since -= 2
    snapshot = first.runtime_data.snapshot()
    second = await add_pdt005(hass, radios, two.entity_id, learn=learn)
    after = assert_fresh_tree(hass, first, first_supply)
    assert_fresh_tree(hass, second, second_supply)
    assert before.state == after.state and before.attributes == after.attributes
    assert first.runtime_data.snapshot() == snapshot
    assert not switch_calls and not radios[0].commands


async def test_genuine_learning_press_can_update_already_powered_sibling(hass, radios):
    registry = er.async_get(hass)
    one = registry.async_get_or_create("switch", "test", "one")
    two = registry.async_get_or_create("switch", "test", "two")
    hass.states.async_set(one.entity_id, "on")
    hass.states.async_set(two.entity_id, "off")
    first = await add_pdt005(hass, radios, one.entity_id, learn=True)
    tree = first.runtime_data
    tree.rf = Estimate(False, Mode.FADING_MIXED)
    tree.plug.since -= 2
    second = await add_pdt005(hass, radios, two.entity_id, learn=True)
    assert tree.rf.mode == Mode.STEADY_WHITE and tree.rf.power is True and tree.desired is True
    assert_fresh_tree(hass, second, "off")
    assert not radios[0].commands


async def test_fresh_off_tree_accepts_explicit_off_and_reconciles_lost_power_on_reload(
    hass, radios
):
    registry = er.async_get(hass)
    plug = registry.async_get_or_create("switch", "test", "one")
    hass.states.async_set(plug.entity_id, "off")
    entry = await add_pdt005(hass, radios, plug.entity_id, learn=False)
    before = assert_fresh_tree(hass, entry, "off")
    light = before.entity_id
    await hass.services.async_call("light", "turn_off", {"entity_id": light}, blocking=True)
    assert entry.runtime_data.desired is False and hass.states.is_state(light, "off")
    assert not hass.states.get(light).attributes.get("assumed_state")
    assert entry.runtime_data.rf == Estimate()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.desired is False

    hass.states.async_set(plug.entity_id, "on")
    await hass.async_block_till_done()
    # Establish state from a sufficiently seasoned power-on and an original
    # remote. The test supplies known RF-off evidence to make NEXT determinate.
    tree = entry.runtime_data
    tree.rf = Estimate(False, Mode.FADING_MIXED)
    tree.plug.since -= 2
    tree.remote(Command.NEXT)
    assert tree.desired is True
    hass.states.async_set(plug.entity_id, "off")
    await hass.async_block_till_done()
    assert tree.desired is False and not hass.states.get(light).attributes.get("assumed_state")

    hass.states.async_set(plug.entity_id, "on")
    await hass.async_block_till_done()
    assert tree.desired is True
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_set(plug.entity_id, "off")
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.desired is False and entry.runtime_data.rf == Estimate()
    assert hass.states.is_state(light, "off") and not radios[0].commands


@pytest.mark.parametrize("disabled", [None, ConfigEntryDisabler.USER])
async def test_reconfigure_retains_invalid_inputs_and_checks_shared_entries(hass, radios, disabled):
    tx, rx = radios
    registry = er.async_get(hass)
    tx_uuid = registry.async_get(tx.entity_id).id
    rx_uuid = registry.async_get(rx.entity_id).id
    one = registry.async_get_or_create("switch", "test", "one")
    two = registry.async_get_or_create("switch", "test", "two")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "model": Model.PDT005,
            "transmitter": tx_uuid,
            "receiver": rx_uuid,
            "smart_plug": one.id,
            "power_supply": "medium",
            "smart_plug_delay": 400,
        },
    )
    sibling = MockConfigEntry(
        domain=DOMAIN,
        data={"model": Model.PDT005, "transmitter": tx_uuid, "smart_plug": two.id},
        disabled_by=disabled,
    )
    entry.add_to_hass(hass)
    sibling.add_to_hass(hass)
    original = dict(entry.data)
    flow = hass.config_entries.flow
    result = await flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    fid = result["flow_id"]
    keys = {key.schema: key for key in result["data_schema"].schema}
    assert keys["receiver"].description["suggested_value"] == rx.entity_id
    result = await flow.async_configure(
        fid,
        {
            "transmitter": rx_uuid,
            "receiver": tx_uuid,
            "smart_plug": tx_uuid,
            "power_supply": "large",
        },
    )
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {
        "transmitter": "transmitter_unusable",
        "receiver": "receiver_unusable",
        "smart_plug": "plug_unavailable",
    }
    keys = {key.schema: key for key in result["data_schema"].schema}
    assert [
        keys[key].description["suggested_value"]
        for key in ("transmitter", "receiver", "smart_plug")
    ] == [
        rx_uuid,
        tx_uuid,
        tx_uuid,
    ]
    assert keys["power_supply"].default() == "large"
    result = await flow.async_configure(
        fid, {"transmitter": tx.entity_id, "smart_plug": two.entity_id}
    )
    assert result["step_id"] == "reconfigure" and result["errors"] == {"base": "duplicate_plug"}
    result = await flow.async_configure(fid, {"transmitter": tx.entity_id})
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "shared_requires_plugs"}
    assert entry.data == original
    result = await flow.async_configure(
        fid, {"transmitter": tx.entity_id, "smart_plug": one.entity_id}
    )
    assert result["reason"] == "reconfigure_successful"
    assert "receiver" not in entry.data and entry.data["smart_plug_delay"] == 400
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_learning_retry_and_dialog_close_release_each_subscription(hass, radios):
    tx, rx = radios
    flow = hass.config_entries.flow
    fid = (await flow.async_init(DOMAIN, context={"source": SOURCE_USER}))["flow_id"]
    subscriptions, removed = [], []
    original = rx.async_subscribe_received_signal
    progressed, started, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @callback
    def subscribe(handler):
        subscriptions.append(handler)
        unbind = original(handler)
        started.set()

        @callback
        def unsubscribe():
            removed.append(handler)
            unbind()
            stopped.set()

        return unsubscribe

    @callback
    def record_progress(event):
        if event.data["flow_id"] == fid:
            progressed.set()

    hass.bus.async_listen(EVENT_DATA_ENTRY_FLOW_PROGRESSED, record_progress)
    with patch.object(rx, "async_subscribe_received_signal", subscribe):
        async with asyncio.timeout(2):
            with patch("custom_components.harf_polygroup.config_flow.LEARN_TIMEOUT", 0):
                await flow.async_configure(
                    fid, {"transmitter": tx.entity_id, "receiver": rx.entity_id}
                )
                await progressed.wait()
            assert len(subscriptions) == len(removed) == 1
            assert flow.async_get(fid)["step_id"] == "retry"
            assert (await flow.async_configure(fid))["type"] == FlowResultType.MENU
            started.clear()
            stopped.clear()
            await flow.async_configure(fid, {"next_step_id": "learn"})
            await started.wait()
            assert subscriptions[0] is not subscriptions[1]
            flow.async_abort(fid)
            await stopped.wait()
    assert subscriptions == removed


@pytest.mark.parametrize(
    "same,first,second", list(product([True, False], [None, "plug1"], [None, "plug1", "plug2"]))
)
async def test_conflicts_include_unloaded(hass, same, first, second):
    entry = MockConfigEntry(domain=DOMAIN, data={"model": Model.PDT015, "smart_plug": first})
    entry.add_to_hass(hass)
    candidate = {"model": Model.PDT015 if same else Model.PDT002, "smart_plug": second}
    expected = None
    if first and first == second:
        expected = "duplicate_plug"
    elif same and not (first and second):
        expected = "shared_requires_plugs"
    assert conflict(hass, candidate) == expected
    assert conflict(hass, candidate, entry.entry_id) is None


async def test_rx_outage_partial_frame_and_rename(rig, radios, hass):
    create, _, _ = rig
    tree = await create(Model.PDT002, receiver=True)
    rx = radios[1]
    tree.desired = True
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 5, 6)
    frame = list(encode(tree.model, Command.UP).pulses[:67])
    rx.emit(RadioFrequencyReceivedSignal(frame[:20]))
    rx._attr_available = False
    rx.async_write_ha_state()
    await hass.async_block_till_done()
    assert tree.rx_online is False and tree.rf.white == 5
    timer = tree._outage
    assert 59 <= timer.when() - hass.loop.time() <= 60
    rx._attr_available = True
    rx.async_write_ha_state()
    await hass.async_block_till_done()
    assert timer.cancelled() and tree.rx_online
    rx.emit(RadioFrequencyReceivedSignal(frame[20:]))
    assert tree.rf.white == 5
    er.async_get(hass).async_update_entity(rx.entity_id, new_entity_id="radio_frequency.renamed")
    await hass.async_block_till_done()
    rx.emit(RadioFrequencyReceivedSignal(frame))
    assert tree.rf.white == 6
    rx._attr_available = False
    rx.async_write_ha_state()
    await hass.async_block_till_done()
    tree._outage.cancel()
    tree._lost()
    assert tree.rf == Estimate() and tree.desired and tree.tx_online


@pytest.mark.parametrize("status", ["missing", "offline", "disabled"])
async def test_transmitter_setup_distinguishes_missing_binding(hass, radios, status):
    registry = er.async_get(hass)
    binding = registry.async_get_or_create("radio_frequency", "test", "old_tx")
    entry = MockConfigEntry(domain=DOMAIN, data={"model": Model.PDT015, "transmitter": binding.id})
    entry.add_to_hass(hass)
    if status == "missing":
        registry.async_remove(binding.entity_id)
        replacement = registry.async_get_or_create(
            "radio_frequency",
            "test",
            "different_tx",
            suggested_object_id=binding.entity_id.split(".", 1)[1],
        )
        assert replacement.entity_id == binding.entity_id and replacement.id != binding.id
    elif status == "disabled":
        registry.async_update_entity(binding.entity_id, disabled_by=er.RegistryEntryDisabler.USER)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    issues = ir.async_get(hass)
    issue_id = f"missing_transmitter_{entry.entry_id}"
    if status == "missing":
        assert entry.state is ConfigEntryState.SETUP_ERROR
        assert issues.async_get_issue(DOMAIN, issue_id).translation_key == "missing_transmitter"
        assert entry.data["transmitter"] == binding.id
        flow = hass.config_entries.flow
        result = await flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
        )
        result = await flow.async_configure(result["flow_id"], {"transmitter": radios[0].entity_id})
        assert result["reason"] == "reconfigure_successful"
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED
        assert issues.async_get_issue(DOMAIN, issue_id) is None
    else:
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert issues.async_get_issue(DOMAIN, issue_id) is None
    assert not radios[0].commands
    assert await hass.config_entries.async_remove(entry.entry_id)


@pytest.mark.parametrize("remove", ["receiver", "smart_plug"])
async def test_deleted_optional_binding_while_loaded_raises_repair(hass, radios, remove):
    registry = er.async_get(hass)
    tx, rx = radios
    plug = registry.async_get_or_create("switch", "test", "old_plug")
    hass.states.async_set(plug.entity_id, "on")
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            "model": Model.PDT015,
            "transmitter": registry.async_get(tx.entity_id).id,
            "receiver": registry.async_get(rx.entity_id).id,
            "smart_plug": plug.id,
        },
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    tree = entry.runtime_data
    tree.desired = True
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 6, 9)
    tree.notify()
    issues = ir.async_get(hass)
    issue_id = f"missing_{remove}_{entry.entry_id}"
    entity_id = rx.entity_id if remove == "receiver" else plug.entity_id
    hass.states.async_set(entity_id, "unavailable")
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id) is None
    registry.async_remove(entity_id)
    await hass.async_block_till_done()
    assert issues.async_get_issue(DOMAIN, issue_id).translation_key == f"missing_{remove}"
    assert entry.state is ConfigEntryState.LOADED
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    if remove == "receiver":
        assert tree.rx_online is False
        assert hass.states.is_state(light, "on")
        with patch.object(tree.clock, "until", autospec=True):
            await hass.services.async_call(
                "light", "turn_on", {"entity_id": light, "effect": Mode.FADING_WHITE}, blocking=True
            )
        assert len(tx.commands) == 1
    else:
        assert hass.states.is_state(light, "unavailable")
        with pytest.raises(HomeAssistantError) as exc:
            await tree.operate("off")
        assert exc.value.translation_key == "plug_unavailable"
        assert not tx.commands
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert issues.async_get_issue(DOMAIN, issue_id) is None


@pytest.mark.parametrize("white,color", [(3, 7), (None, 7), (3, None)])
async def test_restore_only_during_proven_continuous_isolation(hass, rig, white, color):
    from custom_components.harf_polygroup.tree import Tree

    create, manager, _ = rig
    tree = await create(Model.PDT002, plug="one")
    tree.rf = Estimate(True, Mode.FADING_COLOR, white, color)
    hass.states.async_set("switch.one", "off")
    await hass.async_block_till_done()
    manager.clock.time += 2
    await tree.close()
    entry = hass.config_entries.async_get_entry(tree.entry_id)
    restored = Tree(hass, entry, manager)
    await restored.start()
    manager.trees[entry.entry_id] = restored
    assert restored.rf == tree.rf and restored.status == "restored"
    assert restored.plug.since == tree.plug.since
    await restored.close()
    hass.states.async_set("switch.one", "on")
    hass.states.async_set("switch.one", "off")
    current = Tree(hass, entry, manager)
    await current.start()
    manager.trees[entry.entry_id] = current
    assert current.rf == Estimate() and current.status == "unknown"


async def test_changing_relay_delay_invalidates_safe_off_evidence(hass, rig):
    from custom_components.harf_polygroup.tree import Tree

    create, manager, _ = rig
    tree = await create(Model.PDT002, plug="one", plug_delay=500)
    tree.rf = Estimate(True, Mode.STEADY_WHITE, 3, 7)
    hass.states.async_set("switch.one", "off")
    await hass.async_block_till_done()
    manager.clock.time += 1.5  # Past discharge at zero delay, still insufficient at 500 ms.
    assert tree.snapshot()["safe_off"] is None and tree.receptive
    manager.clock.time += 0.5
    assert tree.snapshot()["safe_off"]["delay_ms"] == 500 and not tree.receptive
    await tree.close()
    entry = hass.config_entries.async_get_entry(tree.entry_id)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "smart_plug_delay": 700})
    current = Tree(hass, entry, manager)
    await current.start()
    manager.trees[entry.entry_id] = current
    assert current.plug.delay_ms == 700
    assert current.rf == Estimate() and current.status == "unknown"


async def test_native_light_and_sync_button_services(hass, radios):
    from custom_components.harf_polygroup.native import Clock

    tx = radios[0]
    registry = er.async_get(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Christmas tree",
        data={"model": Model.PDT015, "transmitter": registry.async_get(tx.entity_id).id},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    keys = {
        e.unique_id.removeprefix(entry.entry_id + "_"): e.entity_id
        for e in er.async_entries_for_config_entry(registry, entry.entry_id)
    }
    with patch.object(Clock, "until", autospec=True):
        assert hass.states.get(keys["light"]).attributes["assumed_state"]
        await hass.services.async_call(
            "button", "press", {"entity_id": keys["manual"]}, blocking=True
        )
        assert hass.states.is_state(keys["light"], "off")
        assert "assumed_state" not in hass.states.get(keys["light"]).attributes
        await hass.services.async_call(
            "light",
            "turn_on",
            {"entity_id": keys["light"], "effect": "Steady color"},
            blocking=True,
        )
        assert hass.states.is_state(keys["light"], "on")
        assert hass.states.get(keys["light"]).attributes["effect"] == "steady_color"
        assert hass.states.get(keys["light"]).attributes["effect_list"] == [m.value for m in Mode]
        tree = entry.runtime_data
        await hass.services.async_call(
            "light", "toggle", {"entity_id": keys["light"]}, blocking=True
        )
        assert hass.states.is_state(keys["light"], "off")
        assert len(tx.commands) == 4
        tree._lost()
        assert hass.states.get(keys["light"]).attributes["assumed_state"]


async def test_light_toggle_during_turn_on_brightness_service(hass, radios):
    from custom_components.harf_polygroup.native import Clock

    tx = radios[0]
    registry = er.async_get(hass)
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Christmas tree",
        data={"model": Model.PDT015, "transmitter": registry.async_get(tx.entity_id).id},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    tree = entry.runtime_data
    tree.rf = Estimate(False, Mode.STEADY_WHITE, 3, 8)
    tree.desired = False
    tree.notify()
    light = registry.async_get_entity_id("light", DOMAIN, f"{entry.entry_id}_light")
    entered, release = asyncio.Event(), asyncio.Event()
    sent = []
    up = list(encode(tree.model, Command.UP).pulses)

    async def send(command):
        pulses = command.get_raw_timings()
        sent.append(pulses)
        if pulses == up:
            entered.set()
            await release.wait()

    with patch.object(tx, "async_send_command", send), patch.object(Clock, "until", autospec=True):
        async with asyncio.timeout(2):
            on = asyncio.create_task(
                hass.services.async_call(
                    "light", "turn_on", {"entity_id": light, "brightness": 207}, blocking=True
                )
            )
            await entered.wait()
            await on
            assert hass.states.is_state(light, "on")
            assert "assumed_state" not in hass.states.get(light).attributes
            # Wait for HA to dispatch the second service before releasing the RF provider.
            requested = asyncio.Event()
            prioritize = tree.group.prioritize_power

            def request_power():
                prioritize()
                requested.set()

            with patch.object(tree.group, "prioritize_power", request_power):
                off = asyncio.create_task(
                    hass.services.async_call("light", "toggle", {"entity_id": light}, blocking=True)
                )
                await requested.wait()
                release.set()
                await asyncio.gather(on, off)
    toggle = list(encode(tree.model, Command.TOGGLE).pulses)
    assert sent == [toggle, up, toggle]
    assert hass.states.is_state(light, "off") and tree.rf.white == 4


async def test_exact_transmitter_after_model_identification(hass, radios):
    tx, _ = radios
    flow = hass.config_entries.flow
    with patch.object(type(tx), "supported_frequency_ranges", [(433980000, 433980000)]):
        fid = (await flow.async_init(DOMAIN, context={"source": SOURCE_USER}))["flow_id"]
        await flow.async_configure(fid, {"transmitter": tx.entity_id})
        result = await flow.async_configure(fid, {"model": Model.PDT002})
        assert result["step_id"] == "user"
        assert result["errors"] == {"transmitter": "transmitter_unusable"}
        assert result["data_schema"].schema["transmitter"].config["include_entities"] == []
        flow.async_abort(fid)


async def test_conflict_with_disabled_entry_during_setup(hass, radios):
    from homeassistant.config_entries import ConfigEntryDisabler

    data = {
        "model": Model.PDT005,
        "transmitter": er.async_get(hass).async_get(radios[0].entity_id).id,
    }
    disabled = MockConfigEntry(domain=DOMAIN, data=data, disabled_by=ConfigEntryDisabler.USER)
    disabled.add_to_hass(hass)
    other = MockConfigEntry(domain=DOMAIN, data=data)
    other.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(other.entry_id)
    assert other.state is ConfigEntryState.SETUP_ERROR
    assert not radios[0].commands
