"""Live relay timing configuration for trees with a smart plug."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    if tree.plug:
        add([PlugDelay(tree, "smart_plug_delay")])


class PlugDelay(TreeEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_entity_registry_enabled_default = False
    _attr_native_unit_of_measurement = UnitOfTime.MILLISECONDS
    _attr_native_min_value = 0
    _attr_native_max_value = 10000
    _attr_native_step = 100
    _attr_mode = NumberMode.BOX

    @property
    def native_value(self) -> int:
        return self.tree.plug_delay_ms

    async def async_set_native_value(self, value: float) -> None:
        await self.tree.set_plug_delay(value)
