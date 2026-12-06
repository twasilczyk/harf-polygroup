"""Polygroup Trees sensor platform."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity
from .protocol import Mode, Model
from .tree import Tree

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    keys = ["rf_mode", "sync_status"]
    if tree.model != Model.PDT005:
        keys.extend(["rf_white", "rf_color"])
    add([EstimateSensor(tree, key) for key in keys])


class EstimateSensor(TreeEntity, SensorEntity):
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, tree: Tree, key: str) -> None:
        super().__init__(tree, key)
        if key in ("rf_mode", "sync_status"):
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = (
                [m.value for m in Mode]
                if key == "rf_mode"
                else [
                    "unknown",
                    "brightness_unknown",
                    "synchronizing",
                    "synchronizing_brightness",
                    "estimated",
                    "restored",
                    "interrupted",
                ]
            )

    @property
    def native_value(self) -> str | int | None:
        if self.key == "sync_status":
            return self.tree.status
        if self.key == "rf_mode":
            return self.tree.rf.mode
        return self.tree.rf.white if self.key == "rf_white" else self.tree.rf.color
