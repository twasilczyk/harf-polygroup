"""Polygroup Trees light platform."""

from typing import Any

from homeassistant.components.light import ATTR_EFFECT, ColorMode, LightEntity, LightEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity
from .native import error
from .protocol import Mode

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    add([TreeLight(tree, "light")])


class TreeLight(TreeEntity, LightEntity):
    _attr_name = None
    _attr_supported_color_modes = {ColorMode.ONOFF}
    _attr_color_mode = ColorMode.ONOFF
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = [m.value.replace("_", " ").capitalize() for m in Mode]

    @property
    def assumed_state(self) -> bool:
        if self.tree.desired is None:
            return True
        if self.tree.desired is False and self.tree.plug and self.tree.plug.on is False:
            return False
        return self.tree.rf.power is None

    @property
    def available(self) -> bool:
        if self.tree.plug:
            return not self.tree.syncing and self.tree.plug.on is not None
        return self.tree.tx_online and not self.tree.syncing

    @property
    def is_on(self) -> bool | None:
        return self.tree.desired

    @property
    def effect(self) -> str:
        return self.tree.effect.value.replace("_", " ").capitalize()

    async def async_turn_on(self, **kwargs: Any) -> None:
        value = kwargs.get(ATTR_EFFECT)
        if value is not None and value not in self._attr_effect_list:
            raise error("invalid_effect")
        await self.tree.operate("on", Mode(value.lower().replace(" ", "_")) if value else None)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.tree.operate("off")
