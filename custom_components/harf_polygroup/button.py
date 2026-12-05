"""Polygroup Trees button platform."""

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    add([SyncButton(tree, key) for key in (["manual", "automatic"] if tree.plug else ["manual"])])


class SyncButton(TreeEntity, ButtonEntity):
    _attr_entity_category = EntityCategory.CONFIG

    @property
    def available(self) -> bool:
        return (
            self.tree.tx_online
            and not self.tree.syncing
            and (not self.tree.plug or self.tree.plug.on is not None)
        )

    async def async_press(self) -> None:
        await self.tree.operate(self.key)
