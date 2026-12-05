"""Device identity and push-based entity updates."""

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import Entity

from .native import DOMAIN
from .tree import Tree


class TreeEntity(Entity):
    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(self, tree: Tree, key: str) -> None:
        self.tree, self.key = tree, key
        self._attr_unique_id = f"{tree.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, tree.entry_id)},
            name=tree.name,
            manufacturer="Polygroup",
            model=tree.model.value,
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self.tree.subscribe(self.async_write_ha_state))
