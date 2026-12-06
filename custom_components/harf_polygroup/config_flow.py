"""Select native hardware, identify the tree and validate shared-address isolation."""

import asyncio
import logging
from typing import Any

import probatio as vol
from homeassistant.components.radio_frequency import ModulationType, RadioFrequencyReceivedSignal
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from .config import check_bindings, conflict
from .native import DOMAIN, listen, receivers, transmitters
from .profiles import DEFAULT_SUPPLY, SUPPLIES
from .protocol import Decoder, Model

LEARN_TIMEOUT = 30
_LOGGER = logging.getLogger(__name__)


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
        self.learning: asyncio.Task[Model | None] | None = None

    def entity_id(self, uuid: str | None) -> str | None:
        record = er.async_get(self.hass).async_get(uuid) if uuid else None
        return record.entity_id if record else None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        return await self._radios("user", user_input)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        current = entry.data
        model = Model(current["model"])
        txs, rxs = transmitters(self.hass, model), receivers(self.hass)
        errors: dict[str, str] = {}
        if user_input is None:
            tx_value = self.entity_id(current["transmitter"])
            rx_value = self.entity_id(current.get("receiver"))
            plug_value = self.entity_id(current.get("smart_plug"))
            supply = current.get("power_supply", DEFAULT_SUPPLY[model])
        else:
            tx_value = user_input["transmitter"]
            rx_value = user_input.get("receiver")
            plug_value = user_input.get("smart_plug")
            supply = user_input["power_supply"]
            tx, rx = self._validate_radios(tx_value, rx_value, txs, rxs, errors)
            plug = er.async_get(self.hass).async_get(plug_value) if plug_value else None
            if plug_value and (plug is None or plug.domain != "switch"):
                errors["smart_plug"] = "plug_unavailable"
            if "smart_plug" not in errors:
                # Read entry data at submission so an in-progress form cannot
                # put an older relay delay back after a live number update.
                candidate = dict(current)
                if tx is not None:
                    candidate["transmitter"] = tx.id
                if rx is None:
                    candidate.pop("receiver", None)
                else:
                    candidate["receiver"] = rx.id
                if plug is None:
                    for key in ("smart_plug", "power_supply", "smart_plug_delay"):
                        candidate.pop(key, None)
                else:
                    candidate.update(smart_plug=plug.id, power_supply=supply)
                    if plug.id != current.get("smart_plug"):
                        candidate.pop("smart_plug_delay", None)
                if problem := conflict(self.hass, candidate, entry.entry_id):
                    errors["base"] = problem
                elif not errors:
                    check_bindings(self.hass, entry, candidate)
                    return self.async_update_reload_and_abort(
                        entry, data=candidate, reload_even_if_entry_is_unchanged=False
                    )
        return self.async_show_form(
            step_id="reconfigure",
            last_step=True,
            errors=errors,
            data_schema=vol.Schema(
                {
                    # Keep a selected radio visible if its capabilities or
                    # availability changed while the form was open.
                    **self._radio_fields(
                        txs | ({tx_value} if tx_value else set()),
                        rxs | ({rx_value} if rx_value else set()),
                        tx_value,
                        rx_value,
                    ),
                    vol.Optional(
                        "smart_plug", description={"suggested_value": plug_value}
                    ): selector.EntitySelector(selector.EntitySelectorConfig(domain="switch")),
                    vol.Required("power_supply", default=supply): dropdown(
                        list(SUPPLIES), "power_supply"
                    ),
                }
            ),
        )

    def _validate_radios(
        self,
        tx_value: str,
        rx_value: str | None,
        txs: set[str],
        rxs: set[str],
        errors: dict[str, str],
    ) -> tuple[er.RegistryEntry | None, er.RegistryEntry | None]:
        registry = er.async_get(self.hass)
        tx = registry.async_get(tx_value)
        rx = registry.async_get(rx_value) if rx_value else None
        if not tx or tx.entity_id not in txs:
            errors["transmitter"] = "transmitter_unusable"
        if rx_value and (not rx or rx.entity_id not in rxs):
            errors["receiver"] = "receiver_unusable"
        return tx, rx

    @staticmethod
    def _radio_fields(
        txs: set[str], rxs: set[str], tx_value: str | None, rx_value: str | None
    ) -> dict[vol.Marker, selector.EntitySelector]:
        return {
            vol.Required(
                "transmitter", description={"suggested_value": tx_value}
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain="radio_frequency", include_entities=sorted(txs)
                )
            ),
            vol.Optional(
                "receiver", description={"suggested_value": rx_value} if rx_value else {}
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain="radio_frequency", include_entities=sorted(rxs)
                )
            ),
        }

    async def _radios(self, step: str, values: dict[str, Any] | None) -> ConfigFlowResult:
        txs = transmitters(self.hass, self.data.get("model"))
        rxs = receivers(self.hass)
        errors: dict[str, str] = {}
        if values is not None:
            tx, rx = self._validate_radios(
                values["transmitter"], values.get("receiver"), txs, rxs, errors
            )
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
        tx_default = self.entity_id(self.data.get("transmitter")) or (
            next(iter(txs)) if len(txs) == 1 else None
        )
        rx_default = min(rxs, default=None)
        return self.async_show_form(
            step_id=step,
            errors=errors,
            data_schema=vol.Schema(self._radio_fields(txs, rxs, tx_default, rx_default)),
        )

    async def _learn(self) -> Model | None:
        receiver = self.data["receiver"]
        future: asyncio.Future[Model | None] = self.hass.loop.create_future()
        decoder = Decoder()

        @callback
        def receive(signal: RadioFrequencyReceivedSignal) -> None:
            if signal.modulation == ModulationType.OOK and not future.done():
                try:
                    frames = decoder.feed(signal.timings, self.hass.loop.time())
                except Exception as err:
                    future.set_exception(err)
                    return
                _LOGGER.debug(
                    "Learning receiver=%s decoded=%s partial=%d",
                    receiver,
                    frames,
                    len(decoder.frame),
                )
                if frames:
                    future.set_result(frames[0].model)

        @callback
        def connection(connected: bool) -> None:
            if not connected:
                decoder.reset()
                if not future.done():
                    _LOGGER.debug(
                        "Learning receiver %s unavailable, offering manual setup", receiver
                    )
                    future.set_result(None)

        try:
            stop = listen(self.hass, receiver, receive, connection, purpose="learning")
            try:
                async with asyncio.timeout(LEARN_TIMEOUT):
                    return await future
            finally:
                stop()
        except TimeoutError:
            _LOGGER.debug("Learning timed out for receiver %s after %ss", receiver, LEARN_TIMEOUT)
            return None
        except HomeAssistantError:
            _LOGGER.debug("Learning receiver %s failed", receiver, exc_info=True)
            return None

    async def async_step_learn(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self.learning is None:
            self.learning = self.hass.async_create_background_task(
                self._learn(), "Learn Polygroup remote", eager_start=False
            )
        if not self.learning.done():
            return self.async_show_progress(
                step_id="learn", progress_action="listening", progress_task=self.learning
            )
        task, self.learning = self.learning, None
        try:
            model = task.result() if not task.cancelled() else None
        except Exception:
            _LOGGER.exception(
                "Unexpected RF learning failure for receiver %s", self.data["receiver"]
            )
            model = None
        _LOGGER.debug("Learning complete receiver=%s model=%s", self.data["receiver"], model)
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
        if self.entity_id(self.data.get("transmitter")) not in transmitters(
            self.hass, self.data["model"]
        ):
            form = await self._radios("user", None)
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
                    self.data.pop("smart_plug_delay", None)
                if problem := conflict(self.hass, self.data):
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
                        "smart_plug",
                        description={
                            "suggested_value": self.entity_id(self.data.get("smart_plug"))
                        },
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
                    ): dropdown(list(SUPPLIES), "power_supply"),
                }
            ),
        )

    @callback
    def _finish(self) -> ConfigFlowResult:
        if problem := conflict(self.hass, self.data):
            return self.async_abort(reason=problem)
        return self.async_create_entry(title="Christmas tree", data=self.data)
