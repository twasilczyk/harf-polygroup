"""One configuration entry per physical Polygroup tree."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .config import check_bindings, conflict
from .group import Manager
from .native import DOMAIN, transmitters
from .tree import Tree

type TreeEntry = ConfigEntry[Tree]
PLATFORMS = [
    Platform.LIGHT,
    Platform.BUTTON,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.NUMBER,
]


async def async_setup_entry(hass: HomeAssistant, entry: TreeEntry) -> bool:
    check_bindings(hass, entry, entry.data)
    if problem := conflict(hass, entry.data, entry.entry_id):
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key=problem)
    tx = er.async_get(hass).async_get(entry.data["transmitter"])
    if not tx:
        raise ConfigEntryError(translation_domain=DOMAIN, translation_key="transmitter_missing")
    if tx.entity_id not in transmitters(hass, entry.data["model"]):
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="transmitter_unusable")
    if DOMAIN not in hass.data:
        hass.data[DOMAIN] = Manager(hass)
    manager: Manager = hass.data[DOMAIN]
    tree = entry.runtime_data = Tree(hass, entry, manager)
    try:
        await tree.start()
        manager.trees[entry.entry_id] = tree
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except BaseException:
        await tree.close()
        manager.trees.pop(entry.entry_id, None)
        raise

    @callback
    def binding_removed(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        if event.data["action"] == "remove":
            check_bindings(hass, entry, entry.data)

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, binding_removed))
    # Remove retired brightness controls and conditional entities after reconfiguration.
    registry = er.async_get(hass)
    for key, keep in (
        ("enforce_white", False),
        ("enforce_color", False),
        ("enforce_brightness", False),
        ("white_brightness", False),
        ("color_brightness", False),
        ("automatic", tree.plug),
        ("supply_power", tree.plug),
        ("smart_plug_delay", tree.plug),
        ("receiver", tree.receiver),
    ):
        if not keep:
            for record in er.async_entries_for_config_entry(registry, entry.entry_id):
                if record.platform == DOMAIN and record.unique_id == f"{entry.entry_id}_{key}":
                    registry.async_remove(record.entity_id)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: TreeEntry) -> bool:
    tree = entry.runtime_data
    tree.begin_close()
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        tree.closing = False
        return False
    await tree.close()
    tree.manager.trees.pop(entry.entry_id, None)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: TreeEntry) -> None:
    check_bindings(hass, entry, {})
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
