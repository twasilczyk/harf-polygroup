"""Configuration invariants shared by setup, reconfiguration and RF isolation."""

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

from .native import DOMAIN


def conflict(
    hass: HomeAssistant, data: Mapping[str, Any], exclude: str | None = None
) -> str | None:
    plug = data.get("smart_plug")
    for entry in hass.config_entries.async_entries(DOMAIN, include_ignore=False):
        if entry.entry_id == exclude:
            continue
        sibling_plug = entry.data.get("smart_plug")
        if plug and sibling_plug == plug:
            return "duplicate_plug"
        if entry.data["model"] == data["model"] and not (plug and sibling_plug):
            return "shared_requires_plugs"
    return None
