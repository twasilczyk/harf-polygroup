"""Polygroup Trees binary sensor platform."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity
from .tree import Tree

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    keys = ["rf_power"]
    if tree.plug:
        keys.append("supply_power")
    if tree.receiver:
        keys.append("receiver")
    add([PowerSensor(tree, key) for key in keys])


class PowerSensor(TreeEntity, BinarySensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, tree: Tree, key: str) -> None:
        super().__init__(tree, key)
        self._attr_device_class = (
            BinarySensorDeviceClass.CONNECTIVITY
            if key == "receiver"
            else BinarySensorDeviceClass.POWER
        )

    @property
    def is_on(self) -> bool | None:
        if self.key == "receiver":
            return self.tree.rx_online
        if self.key == "supply_power" and self.tree.plug:
            return self.tree.plug.on
        return self.tree.rf.power
