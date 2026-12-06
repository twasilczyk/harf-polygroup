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


@pytest.fixture(scope="session")
def captured_frames():
    """Signed timings from the real native receiver, including its idle suffix."""
    # fmt: off
    return {
        Model.PDT002: (
            1017, -1008, 1021, -1006, 1031, -997, 1021, -1006,
            1019, -1015, 1011, -2020, 1020, -2018, 1019, -2020,
            1028, -1001, 1020, -1004, 1021, -2018, 1022, -2018,
            1028, -2013, 1019, -1009, 1027, -1000, 1018, -1007,
            1020, -1017, 1012, -1007, 1019, -1007, 1027, -1000,
            1019, -2019, 1027, -1003, 1019, -2018, 1028, -1001,
            1020, -2017, 1030, -2012, 1020, -2025, 1014, -2018,
            1019, -1018, 1012, -2018, 1020, -1015, 1013, -2027,
            1019, -10000,
        ),
        Model.PDT005: (
            -9869,
            997, -994, 993, -1981, 994, -994, 993, -1982,
            995, -994, 992, -1982, 993, -995, 993, -1983,
            994, -1980, 996, -994, 992, -1982, 994, -994,
            993, -1983, 994, -995, 992, -1981, 994, -996,
            994, -993, 993, -995, 994, -992, 993, -995,
            993, -1982, 994, -1982, 994, -993, 993, -995,
            995, -1983, 994, -1982, 995, -1979, 996, -1982,
            993, -995, 993, -994, 992, -1982, 996, -1988,
            995, -10000,
        ),
        "pdt005_incomplete": (
            -9863,
            995, -993, 991, -1980, 995, -992, 993, -1980,
            991, -996, 991, -1979, 994, -992, 994, -1982,
            992, -1982, 992, -992, 994, -1979, 993, -992,
            993, -1980, 992, -993, 993, -1979, 994, -994,
            992, -992, 994, -992, 993, -993, 992, -991,
            993, -1979, 992, -1982, 990, -995, 993, -993,
            994, -1978, 994, -1980, 993, -1980, 993, -1980,
            993, -994, 994, -993, 993, -1977,
            992, -10000,
        ),
    }
    # fmt: on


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

    async def create(model=Model.PDT005, plug=None, receiver=False, plug_delay=0):
        tx, rx = radios
        data = {"model": model, "transmitter": registry.async_get(tx.entity_id).id}
        if receiver:
            selected = rx if receiver is True else receiver
            data["receiver"] = registry.async_get(selected.entity_id).id
        if plug:
            record = registry.async_get_or_create("switch", "test", plug, suggested_object_id=plug)
            data["smart_plug"] = record.id
            data["smart_plug_delay"] = plug_delay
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
