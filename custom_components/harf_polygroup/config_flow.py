"""Select native hardware, identify the tree and validate shared-address isolation."""

import asyncio
from typing import Any

import probatio as vol
from homeassistant.components.radio_frequency import ModulationType, RadioFrequencyReceivedSignal
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .config import conflict
from .native import DOMAIN, listen, receivers, transmitters
from .profiles import DEFAULT_SUPPLY, SUPPLIES
from .protocol import Decoder, Model

LEARN_TIMEOUT = 30


def dropdown(values: list[str], key: str | None = None) -> selector.SelectSelector:
    config = selector.SelectSelectorConfig(
        options=values, mode=selector.SelectSelectorMode.DROPDOWN
    )
    if key:
        config["translation_key"] = key
    return selector.SelectSelector(config)


class PolygroupFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}
        self.entry: ConfigEntry | None = None
        self.learning: asyncio.Task[Model | None] | None = None

    def entity_id(self, key: str) -> str | None:
        uuid = self.data.get(key)
        record = er.async_get(self.hass).async_get(uuid) if uuid else None
        return record.entity_id if record else None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._radios("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if self.entry is None:
            self.entry = self._get_reconfigure_entry()
            self.data = dict(self.entry.data)
        return await self._radios("reconfigure", user_input)

    async def _radios(self, step: str, values: dict[str, Any] | None) -> ConfigFlowResult:
        txs = transmitters(self.hass, self.data.get("model"))
        rxs = receivers(self.hass)
        errors = {}
        if values is not None:
            registry = er.async_get(self.hass)
            tx = registry.async_get(values["transmitter"])
            rx = registry.async_get(values["receiver"]) if values.get("receiver") else None
            if not tx or tx.entity_id not in txs:
                errors["transmitter"] = "transmitter_unusable"
            if values.get("receiver") and (not rx or rx.entity_id not in rxs):
                errors["receiver"] = "receiver_unusable"
            if tx and not errors:
                self.data["transmitter"] = tx.id
                if rx:
                    self.data["receiver"] = rx.id
                else:
                    self.data.pop("receiver", None)
                if "model" in self.data:
                    return await self.async_step_power()
                if rx:
                    return await self.async_step_learn()
                return await self.async_step_model()
        tx_default = self.entity_id("transmitter") or (next(iter(txs)) if len(txs) == 1 else None)
        rx_default = self.entity_id("receiver") if self.entry else min(rxs, default=None)
        return self.async_show_form(
            step_id=step,
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "transmitter", description={"suggested_value": tx_default}
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="radio_frequency", include_entities=sorted(txs)
                        )
                    ),
                    vol.Optional(
                        "receiver",
                        description={"suggested_value": rx_default} if rx_default else {},
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(
                            domain="radio_frequency", include_entities=sorted(rxs)
                        )
                    ),
                }
            ),
        )

    async def _learn(self) -> Model | None:
        future: asyncio.Future[Model] = self.hass.loop.create_future()
        decoder = Decoder()

        @callback
        def receive(signal: RadioFrequencyReceivedSignal) -> None:
            if signal.modulation == ModulationType.OOK and not future.done():
                frames = decoder.feed(signal.timings, self.hass.loop.time())
                if frames:
                    future.set_result(frames[0][0])

        @callback
        def connection(connected: bool) -> None:
            if not connected:
                decoder.reset()

        stop = listen(self.hass, self.data["receiver"], receive, connection)
        try:
            async with asyncio.timeout(LEARN_TIMEOUT):
                return await future
        except TimeoutError:
            return None
        finally:
            stop()

    async def async_step_learn(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self.learning is None:
            self.learning = self.hass.async_create_background_task(
                self._learn(), "Learn Polygroup remote"
            )
        if not self.learning.done():
            return self.async_show_progress(
                step_id="learn", progress_action="listening", progress_task=self.learning
            )
        model = self.learning.result()
        self.learning = None
        if model:
            self.data["model"] = model
        return self.async_show_progress_done(next_step_id="power" if model else "retry")

    async def async_step_retry(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="retry", menu_options=["learn", "model"])

    async def async_step_model(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input:
            self.data["model"] = Model(user_input["model"])
            return await self.async_step_power()
        return self.async_show_form(
            step_id="model",
            data_schema=vol.Schema({vol.Required("model"): dropdown(list(Model), None)}),
        )

    async def async_step_power(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self.entity_id("transmitter") not in transmitters(self.hass, self.data["model"]):
            form = await self._radios("reconfigure" if self.entry else "user", None)
            form["errors"] = {"transmitter": "transmitter_unusable"}
            return form
        errors = {}
        if user_input is not None:
            selected = user_input.get("smart_plug")
            record = er.async_get(self.hass).async_get(selected) if selected else None
            if selected and (not record or record.domain != "switch"):
                errors["smart_plug"] = "plug_unavailable"
            else:
                if record:
                    self.data["smart_plug"] = record.id
                else:
                    self.data.pop("smart_plug", None)
                    self.data.pop("power_supply", None)
                if problem := conflict(
                    self.hass, self.data, self.entry.entry_id if self.entry else None
                ):
                    errors["base"] = problem
                elif record:
                    return await self.async_step_supply()
                else:
                    return self._finish()
        return self.async_show_form(
            step_id="power",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "smart_plug", description={"suggested_value": self.entity_id("smart_plug")}
                    ): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch"))
                }
            ),
        )

    async def async_step_supply(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input:
            self.data["power_supply"] = user_input["power_supply"]
            return self._finish()
        return self.async_show_form(
            step_id="supply",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "power_supply",
                        default=self.data.get("power_supply", DEFAULT_SUPPLY[self.data["model"]]),
                    ): dropdown(list(SUPPLIES), "power_supply")
                }
            ),
        )

    @callback
    def _finish(self) -> ConfigFlowResult:
        if problem := conflict(self.hass, self.data, self.entry.entry_id if self.entry else None):
            return self.async_abort(reason=problem)
        if self.entry:
            return self.async_update_reload_and_abort(self.entry, data=self.data)
        return self.async_create_entry(title="Christmas tree", data=self.data)
