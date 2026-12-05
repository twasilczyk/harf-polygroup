"""Polygroup Trees switch platform."""

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity
from .protocol import Mode, Model
from .state import STEADY
from .tree import Tree

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    if tree.model != Model.PDT005:
        add([Enforce(tree, mode) for mode in STEADY])


class Enforce(TreeEntity, SwitchEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, tree: Tree, mode: Mode) -> None:
        super().__init__(tree, "enforce_" + mode.value.removeprefix("steady_"))
        self.brightness_mode = mode
        self.setting = tree.brightness[mode]

    @property
    def is_on(self) -> bool:
        return self.setting.enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.tree.configure_brightness(self.brightness_mode, enabled=True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.tree.configure_brightness(self.brightness_mode, enabled=False)
