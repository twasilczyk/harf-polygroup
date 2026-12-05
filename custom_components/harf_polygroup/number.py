"""Polygroup Trees number platform."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity
from .native import error
from .protocol import Mode, Model
from .state import STEADY
from .tree import Tree

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    if tree.model != Model.PDT005:
        add([Level(tree, mode) for mode in STEADY])


class Level(TreeEntity, NumberEntity):
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.SLIDER
    _attr_native_min_value = 1
    _attr_native_max_value = 13
    _attr_native_step = 1

    def __init__(self, tree: Tree, mode: Mode) -> None:
        super().__init__(tree, mode.value.removeprefix("steady_") + "_brightness")
        self.brightness_mode = mode
        self.setting = tree.brightness[mode]

    @property
    def available(self) -> bool:
        return self.setting.enabled

    @property
    def native_value(self) -> int:
        return self.setting.level

    async def async_set_native_value(self, value: float) -> None:
        if not 1 <= value <= 13 or int(value) != value:
            raise error("invalid_level")
        await self.tree.configure_brightness(self.brightness_mode, level=int(value))
