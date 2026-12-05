"""Native RF component fixtures and a deterministic operation clock."""

import asyncio

import pytest
from homeassistant.components.radio_frequency import (
    DATA_COMPONENT,
    RadioFrequencyReceiverEntity,
    RadioFrequencyTransmitterEntity,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.harf_polygroup.group import Manager
from custom_components.harf_polygroup.native import DOMAIN, Clock
from custom_components.harf_polygroup.protocol import Model
from custom_components.harf_polygroup.tree import Tree


class TestClock(Clock):
    def __init__(self):
        self.time = 100.0

    def now(self):
        return self.time

    async def until(self, deadline):
        self.time = max(self.time, deadline)
        await asyncio.sleep(0)


class Radio(RadioFrequencyTransmitterEntity):
    _attr_name = "Test transmitter"
    _attr_unique_id = "tx"
    supported_frequency_ranges = [(433000000, 434000000)]

    def __init__(self):
        self.commands = []
        self.sent = None

    async def async_send_command(self, command):
        self.commands.append(command)
        if self.sent:
            self.sent(command)


class Receiver(RadioFrequencyReceiverEntity):
    _attr_name = "Test receiver"
    _attr_unique_id = "rx"
    supported_frequency_ranges = [(433600000, 433600000)]

    def emit(self, signal):
        self._handle_received_signal(signal)


@pytest.fixture
async def radios(hass):
    assert await async_setup_component(hass, "radio_frequency", {})
    tx, rx = Radio(), Receiver()
    await hass.data[DATA_COMPONENT].async_add_entities([tx, rx])
    return tx, rx


@pytest.fixture
async def rig(hass, radios):
    manager = Manager(hass)
    manager.clock = TestClock()
    registry = er.async_get(hass)
    transitions = []

    async def toggle(call):
        entity = call.data["entity_id"]
        new = "on" if call.service == "turn_on" else "off"
        transitions.append((entity, new, manager.clock.now()))
        hass.states.async_set(entity, new)

    for name in ("turn_off", "turn_on"):
        hass.services.async_register("switch", name, toggle)

    async def create(model=Model.PDT005, plug=None, receiver=False):
        tx, rx = radios
        data = {"model": model, "transmitter": registry.async_get(tx.entity_id).id}
        if receiver:
            data["receiver"] = registry.async_get(rx.entity_id).id
        if plug:
            record = registry.async_get_or_create("switch", "test", plug, suggested_object_id=plug)
            data["smart_plug"] = record.id
            hass.states.async_set(record.entity_id, "on")
        entry = MockConfigEntry(domain=DOMAIN, data=data, title="Christmas tree")
        entry.add_to_hass(hass)
        tree = Tree(hass, entry, manager)
        await tree.start()
        manager.trees[entry.entry_id] = tree
        return tree

    yield create, manager, transitions
    for tree in manager.trees.values():
        await tree.close()
