"""Native light controls with optimistic targets and inferred RF state."""

from contextvars import ContextVar
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_BRIGHTNESS_PCT,
    ATTR_BRIGHTNESS_STEP,
    ATTR_BRIGHTNESS_STEP_PCT,
    ATTR_EFFECT,
    ATTR_SUPPORTED_COLOR_MODES,
    ATTR_WHITE,
    ColorMode,
    LightEntity,
    LightEntityFeature,
)
from homeassistant.const import EVENT_CALL_SERVICE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import TreeEntry
from .entity import TreeEntity
from .native import error
from .protocol import Mode, Model
from .state import STEADY
from .tree import Tree

PARALLEL_UPDATES = 0

_BRIGHTNESS_ARGUMENTS = {
    ATTR_BRIGHTNESS,
    ATTR_BRIGHTNESS_PCT,
    ATTR_BRIGHTNESS_STEP,
    ATTR_BRIGHTNESS_STEP_PCT,
}
_light_call: ContextVar[Event | None] = ContextVar("polygroup_light_call", default=None)


@callback
def _record_light_call(event: Event) -> None:
    # The service event precedes core's per-light default profile processing.
    # Task-local state also follows HA's fan-out to multiple target entities.
    if event.data["domain"] == "light":
        _light_call.set(event)


async def async_setup_entry(
    hass: HomeAssistant, entry: TreeEntry, add: AddConfigEntryEntitiesCallback
) -> None:
    tree = entry.runtime_data
    add([TreeLight(tree, "light")])


class TreeLight(TreeEntity, LightEntity):
    _attr_name = None
    _attr_supported_features = LightEntityFeature.EFFECT
    _attr_effect_list = [m.value for m in Mode]

    def __init__(self, tree: Tree, key: str) -> None:
        super().__init__(tree, key)
        self._attr_supported_color_modes = {
            ColorMode.ONOFF if tree.model == Model.PDT005 else ColorMode.BRIGHTNESS
        }

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self.tree.model != Model.PDT005:
            self.async_on_remove(self.hass.bus.async_listen(EVENT_CALL_SERVICE, _record_light_call))

    @property
    def color_mode(self) -> ColorMode:
        mode = self.tree.intended_effect
        if (
            self.tree.model != Model.PDT005
            and self.is_on
            and self.tree.rf.power
            and self.tree.rf.mode == mode
            and mode in STEADY
            and (
                not self.tree.plug or self.tree.plug.on is True or self.tree.isolated_by is not None
            )
        ):
            return ColorMode.BRIGHTNESS
        return ColorMode.ONOFF

    @property
    def capability_attributes(self) -> dict[str, Any]:
        # The default dashboard selects its slider from supported_color_modes.
        # Advertise the current control while allowing a service call to select
        # a steady effect and its brightness together from any previous effect.
        data = super().capability_attributes
        data[ATTR_SUPPORTED_COLOR_MODES] = [self.color_mode.value]
        return data

    @property
    def brightness(self) -> int | None:
        if self.color_mode != ColorMode.BRIGHTNESS:
            return None
        mode = self.tree.intended_effect
        level = self.tree.rf.white if mode == Mode.STEADY_WHITE else self.tree.rf.color
        pending = self.tree.pending_brightness
        if (
            pending is not None
            and pending.mode == mode
            and pending.revision == self.tree.group.revision
        ):
            level = pending.level
        # Both scales start at 1. Zero is HA's separate turn-off action.
        return max(3, 1 + round((level - 1) * 254 / 12)) if level is not None else None

    @property
    def assumed_state(self) -> bool:
        if self.tree.pending_control is not None:
            return False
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
        return self.tree.intended_power

    @property
    def effect(self) -> str:
        return self.tree.intended_effect.value

    async def async_turn_on(self, **kwargs: Any) -> None:
        value = kwargs.get(ATTR_EFFECT)
        if value is not None and value.lower().replace(" ", "_") not in self._attr_effect_list:
            raise error("invalid_effect")
        brightness = kwargs.get(ATTR_BRIGHTNESS)
        call = _light_call.get()
        if (
            call
            and call.context is self._context
            and _BRIGHTNESS_ARGUMENTS.isdisjoint(call.data["service_data"])
        ):
            brightness = None
        level = 1 + round((brightness - 1) * 12 / 254) if brightness is not None else None
        await self.tree.operate(
            "on", Mode(value.lower().replace(" ", "_")) if value else None, level=level
        )

    async def async_turn_off(self, **kwargs: Any) -> None:
        call = _light_call.get()
        if self.tree.model != Model.PDT005 and call and call.context is self._context:
            service = call.data["service"]
            original = call.data["service_data"]
            if (
                (service == "turn_on" or (service == "toggle" and not self.is_on))
                and _BRIGHTNESS_ARGUMENTS.isdisjoint(original)
                and original.get(ATTR_WHITE) != 0
            ):
                # HA routes a zero-brightness default profile straight here.
                await self.async_turn_on(**{ATTR_EFFECT: original.get(ATTR_EFFECT)})
                return
        await self.tree.operate("off")
