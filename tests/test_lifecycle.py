"""Exercise configuration, platform services and registry identity through HA."""

import asyncio
from itertools import product
from unittest.mock import patch

import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.config import conflict
from custom_components.harf_polygroup.native import DOMAIN
from custom_components.harf_polygroup.profiles import DEFAULT_SUPPLY
from custom_components.harf_polygroup.protocol import Command, Mode, Model, encode
from custom_components.harf_polygroup.state import Estimate


@pytest.mark.parametrize("model", list(Model))
async def test_inventory_passive_reload_and_reconfigure(hass, radios, model):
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
    entry = (await flow.async_configure(fid, {"power_supply": "xlarge"}))["result"]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.data["smart_plug"] == plug.id

    def entities():
        return {
            e.unique_id.removeprefix(entry.entry_id + "_"): e.entity_id
            for e in er.async_entries_for_config_entry(registry, entry.entry_id)
        }

    initial = entities()
    expected = {
        "manual",
        "automatic",
        "light",
        "rf_power",
        "supply_power",
        "rf_mode",
        "sync_status",
    }
    dimming = {
        "enforce_white",
        "enforce_color",
        "white_brightness",
        "color_brightness",
        "rf_white",
        "rf_color",
    }
    assert initial.keys() == (expected | (dimming if model != Model.PDT005 else set()))
    assert hass.states.get(initial["light"]).attributes["friendly_name"] == "Christmas tree"
    if model != Model.PDT005:
        assert hass.states.is_state(initial["white_brightness"], "unavailable")
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": initial["enforce_white"]}, blocking=True
        )
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": initial["white_brightness"], "value": 5},
            blocking=True,
        )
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
        assert float(hass.states.get(initial["white_brightness"]).state) == 5
    result = await flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    fid = result["flow_id"]
    assert (await flow.async_configure(fid, {"transmitter": tx.entity_id}))["step_id"] == "power"
    result = await flow.async_configure(fid, {})
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert "smart_plug" not in entry.data and "power_supply" not in entry.data
    assert entities() == {
        k: v for k, v in initial.items() if k not in ("automatic", "supply_power")
    }
    assert not tx.commands and hass.states.is_state(plug.entity_id, "off")
    await hass.config_entries.async_remove(entry.entry_id)
    assert await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_load() is None


@pytest.mark.parametrize("timeout", [True, False])
async def test_remote_learning_and_timeout_menu(hass, radios, timeout):
    tx, rx = radios
    flow = hass.config_entries.flow
    fid = (await flow.async_init(DOMAIN, context={"source": SOURCE_USER}))["flow_id"]
    with patch("custom_components.harf_polygroup.config_flow.LEARN_TIMEOUT", 0 if timeout else 30):
        result = await flow.async_configure(
            fid, {"transmitter": tx.entity_id, "receiver": rx.entity_id}
        )
        assert result["step_id"] == "learn"
        await asyncio.sleep(0)
        if not timeout:
            frame = list(encode(Model.PDT002, Command.NEXT).pulses)
            for part in (frame[:14], frame[14:]):
                rx.emit(RadioFrequencyReceivedSignal(part))
        await hass.async_block_till_done(wait_background_tasks=True)
    result = await flow.async_configure(fid)
    if timeout:
        assert result["step_id"] == "retry" and set(result["menu_options"]) == {"learn", "model"}
        result = await flow.async_configure(fid, {"next_step_id": "model"})
        result = await flow.async_configure(fid, {"model": Model.PDT002})
    assert result["step_id"] == "power"
    entry = (await flow.async_configure(fid, {}))["result"]
    await hass.async_block_till_done()
    assert entry.data["model"] == Model.PDT002 and entry.runtime_data.rx_online
    assert not tx.commands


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


async def test_restore_only_during_proven_continuous_isolation(hass, rig):
    from custom_components.harf_polygroup.tree import Tree

    create, manager, _ = rig
    tree = await create(Model.PDT002, plug="one")
    tree.rf = Estimate(True, Mode.FADING_COLOR, 3, 7)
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
        assert hass.states.get(keys["light"]).attributes["effect"] == "Steady color"
        tree = entry.runtime_data
        tree.rf.color = 10
        initial = len(tx.commands)
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": keys["enforce_color"]}, blocking=True
        )
        assert tree.rf.color == 13 and len(tx.commands) == initial + 3
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": keys["color_brightness"], "value": 11},
            blocking=True,
        )
        assert tree.rf.color == 11 and len(tx.commands) == initial + 5
        await hass.services.async_call(
            "switch", "turn_on", {"entity_id": keys["enforce_white"]}, blocking=True
        )
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": keys["white_brightness"], "value": 5},
            blocking=True,
        )
        assert tree.brightness[Mode.STEADY_WHITE].level == 5 and len(tx.commands) == initial + 5
        await hass.services.async_call(
            "light", "toggle", {"entity_id": keys["light"]}, blocking=True
        )
        assert hass.states.is_state(keys["light"], "off")
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": keys["color_brightness"], "value": 7},
            blocking=True,
        )
        assert len(tx.commands) == initial + 6 and tree.rf.color == 11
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
    tree.brightness[Mode.STEADY_WHITE].enabled = True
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
                hass.services.async_call("light", "turn_on", {"entity_id": light}, blocking=True)
            )
            await entered.wait()
            assert hass.states.is_state(light, "on") and not on.done()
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
