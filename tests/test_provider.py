"""A native provider unload replaces the receiver object behind its stable UUID."""

from unittest.mock import patch

import pytest
from homeassistant.components.radio_frequency import RadioFrequencyReceivedSignal
from homeassistant.config_entries import ConfigFlow
from homeassistant.const import Platform
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    mock_config_flow,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant.components.radio_frequency.common import MockRadioFrequencyReceiverEntity

from custom_components.harf_polygroup.native import listen


@pytest.fixture
async def provider(hass, radios):
    async def setup(hass, entry):
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.RADIO_FREQUENCY])

    async def unload(hass, entry):
        await hass.config_entries.async_unload_platforms_or_raise(entry, [Platform.RADIO_FREQUENCY])

    async def add(hass, entry, async_add_entities):
        receiver = MockRadioFrequencyReceiverEntity(
            "removable", [(433000000, 434000000)], "Removable"
        )
        entry.runtime_data = receiver
        async_add_entities([receiver])

    mock_integration(
        hass, MockModule("esphome", async_setup_entry=setup, async_unload_entry=unload)
    )
    mock_platform(hass, "esphome.radio_frequency", MockPlatform(async_setup_entry=add))
    mock_platform(hass, "esphome.config_flow")
    entry = MockConfigEntry(domain="esphome")
    entry.add_to_hass(hass)
    with mock_config_flow("esphome", ConfigFlow):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry
        await hass.config_entries.async_unload(entry.entry_id)


async def test_native_replacement_and_cleanup(hass, provider):
    old = provider.runtime_data
    seen, connected = [], []
    stop = listen(
        hass, er.async_get(hass).async_get(old.entity_id).id, seen.append, connected.append
    )
    signal = RadioFrequencyReceivedSignal([9900, -5900])
    old._handle_received_signal(signal)
    assert seen == [signal] and connected[-1]
    assert await hass.config_entries.async_reload(provider.entry_id)
    await hass.async_block_till_done()
    new = provider.runtime_data
    assert new is not old and False in connected and connected[-1]
    with patch.object(old, "async_write_ha_state"):
        old._handle_received_signal(signal)
    new._handle_received_signal(signal)
    assert len(seen) == 2
    stop()
    new._handle_received_signal(signal)
    assert len(seen) == 2
