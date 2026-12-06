"""Configuration invariants shared by setup, reconfiguration and RF isolation."""

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .native import DOMAIN


@callback
def check_bindings(hass: HomeAssistant, entry: ConfigEntry, data: Mapping[str, Any]) -> None:
    """Report deleted UUIDs, independently of provider availability."""
    registry = er.async_get(hass)
    for key in ("transmitter", "receiver", "smart_plug"):
        issue_id = f"missing_{key}_{entry.entry_id}"
        if (uuid := data.get(key)) and registry.async_get(uuid) is None:
            ir.async_create_issue(
                hass,
                DOMAIN,
                issue_id,
                config_entry_id=entry.entry_id,
                is_fixable=False,
                severity=ir.IssueSeverity.ERROR
                if key == "transmitter"
                else ir.IssueSeverity.WARNING,
                translation_key=f"missing_{key}",
                translation_placeholders={"tree": entry.title},
            )
        else:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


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
