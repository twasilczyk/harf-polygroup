"""Native HA radio and switch bindings. All persistent references are registry UUIDs."""

import asyncio
import logging
from collections.abc import Callable
from contextlib import ExitStack

from homeassistant.components.radio_frequency import (
    DATA_COMPONENT,
    ModulationType,
    RadioFrequencyCommand,
    RadioFrequencyReceivedSignal,
    RadioFrequencyReceiverEntity,
    async_get_receivers,
    async_get_transmitters,
    async_send_command,
    async_subscribe_receiver,
)
from homeassistant.const import (
    ATTR_RESTORED,
    EVENT_CALL_SERVICE,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import (
    CALLBACK_TYPE,
    Context,
    Event,
    EventStateChangedData,
    HomeAssistant,
    State,
    callback,
)
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import target as target_helpers
from homeassistant.helpers.event import async_track_state_change_event

from .protocol import PROFILES, Burst, Model

DOMAIN = "harf_polygroup"
_LOGGER = logging.getLogger(__name__)


def error(key: str) -> HomeAssistantError:
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)


def transmitters(hass: HomeAssistant, model: Model | None = None) -> set[str]:
    try:
        return {
            eid
            for m in ([model] if model else Model)
            for eid in async_get_transmitters(hass, PROFILES[m].frequency, ModulationType.OOK)
        }
    except HomeAssistantError:
        return set()


def receivers(hass: HomeAssistant) -> set[str]:
    try:
        result = {
            eid
            for p in PROFILES.values()
            for eid in async_get_receivers(hass, p.frequency, ModulationType.OOK)
        }
    except HomeAssistantError:
        return set()
    for entity in hass.data[DATA_COMPONENT].entities:
        if (
            isinstance(entity, RadioFrequencyReceiverEntity)
            and entity.supports_modulation(ModulationType.OOK)
            and any(
                low - 500000 <= p.frequency <= high + 500000
                for p in PROFILES.values()
                for low, high in entity.supported_frequency_ranges
            )
        ):
            result.add(entity.entity_id)
    return {eid for eid in result if er.async_get(hass).async_get(eid)}


def online(state: State | None) -> bool:
    # An idle native radio reports unknown until the first send/receive.
    return (
        state is not None
        and state.state != STATE_UNAVAILABLE
        and not state.attributes.get(ATTR_RESTORED)
    )


def watch(hass: HomeAssistant, uuid: str, update: Callable[[State | None], None]) -> CALLBACK_TYPE:
    """Follow one registry binding across renames and provider restarts."""
    listeners = ExitStack()
    bound: str | None = None

    @callback
    def changed(event: Event[EventStateChangedData]) -> None:
        if event.data["entity_id"] == bound:
            update(event.data["new_state"])

    @callback
    def bind(event: Event[er.EventEntityRegistryUpdatedData] | None = None) -> None:
        nonlocal bound
        record = er.async_get(hass).async_get(uuid)
        eid = record.entity_id if record else None
        if event is not None and eid == bound:
            return
        listeners.close()
        if bound is not None:
            update(None)
        bound = eid
        if eid:
            listeners.callback(async_track_state_change_event(hass, eid, changed))
        update(hass.states.get(eid) if eid else None)

    unsub = hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, bind)

    @callback
    def close() -> None:
        unsub()
        listeners.close()

    try:
        bind()
    except BaseException:
        close()
        raise

    return close


def listen(
    hass: HomeAssistant,
    uuid: str,
    receive: Callable[[RadioFrequencyReceivedSignal], None],
    connection: Callable[[bool], None],
    *,
    purpose: str = "operation",
) -> CALLBACK_TYPE:
    detach: CALLBACK_TYPE | None = None
    last_callback: float | None = None

    @callback
    def received(signal: RadioFrequencyReceivedSignal) -> None:
        nonlocal last_callback
        now = hass.loop.time()
        _LOGGER.debug(
            "RX receiver=%s purpose=%s monotonic=%.6f delta=%s count=%d modulation=%s, pulses=%s",
            uuid,
            purpose,
            now,
            None if last_callback is None else now - last_callback,
            len(signal.timings),
            signal.modulation,
            signal.timings,
        )
        last_callback = now
        receive(signal)

    @callback
    def disconnect() -> None:
        nonlocal detach, last_callback
        release, detach = detach, None
        last_callback = None
        if release:
            try:
                release()
            except HomeAssistantError:
                _LOGGER.debug("RF unsubscribe failed for %s (%s)", uuid, purpose, exc_info=True)

    @callback
    def update(state: State | None) -> None:
        nonlocal detach
        if not online(state):
            disconnect()
        elif detach is None:
            try:
                detach = async_subscribe_receiver(hass, uuid, received)
            except HomeAssistantError:
                _LOGGER.debug("RF subscription failed for %s (%s)", uuid, purpose, exc_info=True)
            else:
                _LOGGER.debug("RF subscription established for %s (%s)", uuid, purpose)
        connection(detach is not None)

    try:
        stop = watch(hass, uuid, update)
    except BaseException:
        disconnect()
        raise

    @callback
    def close() -> None:
        stop()
        disconnect()

    return close


class Clock:
    def now(self) -> float:
        return asyncio.get_running_loop().time()

    async def until(self, deadline: float) -> None:
        if (remaining := deadline - self.now()) > 0:
            await asyncio.sleep(remaining)


class Waveform(RadioFrequencyCommand):
    def __init__(self, model: Model, burst: Burst) -> None:
        super().__init__(
            frequency=PROFILES[model].frequency, modulation=ModulationType.OOK, repeat_count=0
        )
        self.burst = burst

    def get_raw_timings(self) -> list[int]:
        return list(self.burst.pulses)


class Transmitter:
    def __init__(self, hass: HomeAssistant, uuid: str, clock: Clock) -> None:
        self.hass, self.uuid, self.clock = hass, uuid, clock
        self.lock = asyncio.Lock()
        self._turn = asyncio.Lock()
        self.ready = 0.0

    async def send(
        self,
        model: Model,
        burst: Burst,
        check: Callable[[], None],
        started: Callable[[], None],
        deadlines: Callable[[float, float], None],
    ) -> None:
        """Hold the radio until estimated completion, including ambiguous submissions."""
        # FIFO admission lets an already waiting identity go ahead of the
        # next brightness step. Group cooldowns elapse before joining this queue.
        async with self._turn:
            ready = self.ready
            await self.clock.until(ready)
            async with self.lock:
                if self.ready > ready:
                    await self.clock.until(self.ready)
                check()
                entry = er.async_get(self.hass).async_get(self.uuid)
                if (
                    not entry
                    or entry.entity_id not in transmitters(self.hass, model)
                    or not online(self.hass.states.get(entry.entity_id))
                ):
                    raise error("transmitter_unusable")
                started()
                try:
                    async with asyncio.timeout(10):
                        await async_send_command(self.hass, self.uuid, Waveform(model, burst))
                except Exception as exc:
                    raise error("rf_failed") from exc
                finally:
                    # Native API returns submission status only. Measure from its return.
                    returned = self.clock.now()
                    complete = returned + (burst.duration + burst.period) / 1e6
                    cooldown = returned + (burst.duration + burst.silence) / 1e6
                    self.ready = max(complete, cooldown)
                    deadlines(complete, self.ready)
                    await self.clock.until(complete)


class Plug:
    """Confirm transitions once and keep continuous elapsed-state evidence."""

    def __init__(
        self,
        hass: HomeAssistant,
        uuid: str,
        clock: Clock,
        transition: Callable[[bool | None, float | None, bool], None],
        delay_ms: int = 0,
    ) -> None:
        self.hass, self.uuid, self.clock = hass, uuid, clock
        self.transition = transition
        self.delay_ms = delay_ms
        self.on: bool | None = None
        self.since = clock.now()
        self.expected: bool | None = None
        self.changed = asyncio.Event()
        self.context = Context()
        self.stop = watch(hass, uuid, self._update)

    def deadline(self, duration_ms: int) -> float:
        """Allow for the relay and the supply from the observed transition."""
        return self.since + (self.delay_ms + duration_ms) / 1000

    @property
    def off_state_token(self) -> str | None:
        entry = er.async_get(self.hass).async_get(self.uuid)
        state = self.hass.states.get(entry.entity_id) if entry else None
        if self.on is False and state and online(state) and state.state == STATE_OFF:
            return state.last_changed.isoformat()
        return None

    def watch_requests(self, override: Callable[[str], None]) -> CALLBACK_TYPE:
        """Notice competing service intent even if the relay is already in that state."""

        @callback
        def requested(event: Event) -> None:
            service = event.data["service"]
            if (
                event.context.id == self.context.id
                or event.data["domain"] not in ("switch", "homeassistant")
                or service not in ("turn_off", "turn_on", "toggle")
            ):
                return
            record = er.async_get(self.hass).async_get(self.uuid)
            if not record:
                return
            data = event.data["service_data"]
            selection = target_helpers.TargetSelection(data)
            if data.get("entity_id") == "all":
                matched = record.entity_id not in target_helpers.async_extract_excluded_entity_ids(
                    self.hass, selection, True
                )
            else:
                targets = target_helpers.async_extract_referenced_entity_ids(
                    self.hass, selection, True
                )
                matched = record.entity_id in targets.referenced | targets.indirectly_referenced
            if matched:
                override(service)

        return self.hass.bus.async_listen(EVENT_CALL_SERVICE, requested)

    @callback
    def _update(self, state: State | None) -> None:
        value = None
        if state and online(state) and state.state in (STATE_ON, STATE_OFF):
            value = state.state == STATE_ON
        if value == self.on:
            return
        now = self.clock.now()
        elapsed = max(0.0, now - self.deadline(0)) if self.on is not None else None
        internal = value is not None and value == self.expected
        self.expected = None
        self.on, self.since = value, now
        self.changed.set()
        self.transition(value, elapsed, internal)

    async def set(self, value: bool) -> None:
        if self.on is value:
            return
        entry = er.async_get(self.hass).async_get(self.uuid)
        if self.on is None or entry is None:
            raise error("plug_unavailable")
        self.changed.clear()
        self.expected = value
        try:
            async with asyncio.timeout(10):
                try:
                    await self.hass.services.async_call(
                        "switch",
                        "turn_on" if value else "turn_off",
                        {"entity_id": entry.entity_id},
                        blocking=True,
                        context=self.context,
                    )
                except Exception as exc:
                    # A relay can change even when its provider raises. Keep
                    # ownership until confirmation or the original timeout so
                    # isolation cleanup sees the transition and can restore it.
                    await self.changed.wait()
                    raise error("plug_unavailable") from exc
                await self.changed.wait()
                if self.on is not value:
                    raise error("plug_unavailable")
        except TimeoutError as exc:
            raise error("plug_timeout") from exc
        finally:
            self.expected = None
