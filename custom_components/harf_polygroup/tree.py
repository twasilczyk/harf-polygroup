"""Desired state, receiver estimates and physical operations for one config entry."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal

from homeassistant.components.radio_frequency import ModulationType, RadioFrequencyReceivedSignal
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.storage import Store

from .group import Manager, Operation
from .native import DOMAIN, Plug, error, listen, online, transmitters, watch
from .profiles import DEFAULT_SUPPLY, SUPPLIES
from .protocol import Command, Decoder, Mode, Model, encode
from .state import STEADY, Estimate, NeedsSync, brightness_plan, plan

_LOGGER = logging.getLogger(__name__)


class _BrightnessChanged(Exception):
    """A newer request superseded an adjustment before RF submission."""


@dataclass(frozen=True)
class ControlTarget:
    power: bool
    mode: Mode
    revision: int


@dataclass(frozen=True)
class BrightnessTarget:
    mode: Mode
    level: int
    generation: int
    revision: int


class Tree:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, manager: Manager) -> None:
        self.hass, self.manager, self.entry_id = hass, manager, entry.entry_id
        self._entry = entry
        self.name = entry.title
        self.model = Model(entry.data["model"])
        self.group, self.clock = manager.groups[self.model], manager.clock
        self.radio = manager.radio(entry.data["transmitter"])
        self.receiver: str | None = entry.data.get("receiver")
        self.plug_uuid: str | None = entry.data.get("smart_plug")
        self.plug_delay_ms: int = entry.data.get("smart_plug_delay", 0)
        self.supply = SUPPLIES[entry.data.get("power_supply", DEFAULT_SUPPLY[self.model])]
        self.plug: Plug | None = None
        self.isolated_by: Operation | None = None
        self.external_revision = 0
        self.tx_online = False
        self.rx_online: bool | None = None
        self.closing = False
        self.syncing = False
        self.status_provenance: Literal["restored", "interrupted"] | None = None
        self._brightness_recovery: BrightnessTarget | None = None
        self.desired: bool | None = None
        self.effect = Mode.STEADY_WHITE
        self.rf = Estimate()
        self.in_flight: Command | None = None
        self.partial_accounted = False
        self.pending_brightness: BrightnessTarget | None = None
        self._brightness_task: asyncio.Task[None] | None = None
        self.pending_control: ControlTarget | None = None
        self._control_revision = 0
        self._control_requests = 0
        self._store = Store[dict[str, Any]](hass, 1, f"{DOMAIN}.{self.entry_id}")
        self._cleanup = ExitStack()
        self.listeners: set[Callable[[], None]] = set()
        self._decoder = Decoder()
        self._outage: asyncio.TimerHandle | None = None
        self._starting = True

    @property
    def intended_power(self) -> bool | None:
        return self.pending_control.power if self.pending_control else self.desired

    @property
    def intended_effect(self) -> Mode:
        return self.pending_control.mode if self.pending_control else self.effect

    @property
    def status(self) -> str:
        if self.syncing:
            return "synchronizing"
        if self.rf.power is None or (self.rf.power and self.rf.mode is None):
            return "interrupted" if self.status_provenance == "interrupted" else "unknown"
        if (
            self.rf.power
            and (not self.plug or self.plug.on is not False or self.isolated_by is not None)
            and self.model != Model.PDT005
            and self.rf.mode in STEADY
        ):
            brightness = self.rf.white if self.rf.mode == Mode.STEADY_WHITE else self.rf.color
            pending = self.pending_brightness
            if (
                pending is not None
                and pending.mode == self.rf.mode
                and pending.generation == self.group.power_generation
                and pending.revision == self.group.revision
                and (brightness is None or self._brightness_recovery is pending)
            ):
                return "synchronizing_brightness"
            if brightness is None and self.status_provenance != "interrupted":
                return "brightness_unknown"
        return self.status_provenance or "estimated"

    def snapshot(self) -> dict[str, Any]:
        safe_off = None
        if (
            self.plug
            and self.clock.now() >= self.plug.deadline(self.supply.discharge)
            and (token := self.plug.off_state_token)
        ):
            safe_off = {
                "session": self.manager.session_id,
                "plug": self.plug.uuid,
                "state": token,
                "since": self.plug.since,
                "delay_ms": self.plug.delay_ms,
                "supply": asdict(self.supply),
            }
        return {
            "power": self.desired,
            "mode": self.effect,
            "inferred": asdict(self.rf),
            "safe_off": safe_off,
        }

    def notify(self) -> None:
        if not self._starting and not self.closing:
            self._store.async_delay_save(self.snapshot, 1)
        for cb in tuple(self.listeners):
            cb()

    def subscribe(self, cb: Callable[[], None]) -> CALLBACK_TYPE:
        self.listeners.add(cb)
        return lambda: self.listeners.discard(cb)

    async def start(self) -> None:
        saved = await self._store.async_load() or {}
        self.desired = saved.get("power") if isinstance(saved.get("power"), bool) else None
        if saved.get("mode") in list(Mode):
            self.effect = Mode(saved["mode"])
        if self.plug_uuid:
            self.plug = Plug(
                self.hass, self.plug_uuid, self.clock, self._power_changed, self.plug_delay_ms
            )
            self._cleanup.callback(self.plug.stop)
            if self.plug.on is False and self.desired is True:
                # A restored ON light must reflect a supply that went off
                # while this tree was unobserved.
                self.desired = False
            # Only a continuously discharged supply in this HA session excludes
            # unseen RF or AC changes. Wall-clock time alone cannot prove this.
            evidence = saved.get("safe_off") or {}
            if (
                evidence.get("session") == self.manager.session_id
                and evidence.get("plug") == self.plug_uuid
                and self.plug.off_state_token
                and evidence.get("state") == self.plug.off_state_token
                and evidence.get("supply") == asdict(self.supply)
                and evidence.get("delay_ms", 0) == self.plug.delay_ms
            ):
                self.plug.since = evidence["since"]
                stored = saved["inferred"]
                self.rf = Estimate(
                    stored["power"],
                    Mode(stored["mode"]) if stored["mode"] else None,
                    stored["white"],
                    stored["color"],
                )
                self.status_provenance = "restored"
        self._cleanup.callback(watch(self.hass, self.radio.uuid, self._tx_changed))
        if self.receiver:
            self._cleanup.callback(
                listen(self.hass, self.receiver, self._receive, self._connection)
            )
        self._starting = False
        if "brightness" in saved or "enforce_brightness" in saved:
            await self._store.async_save(self.snapshot())

    @callback
    def _tx_changed(self, state: State | None) -> None:
        self.tx_online = bool(
            state and online(state) and state.entity_id in transmitters(self.hass, self.model)
        )
        self.notify()

    @callback
    def _connection(self, connected: bool) -> None:
        if connected == self.rx_online:
            return
        self.rx_online = connected
        self._decoder.reset()
        if self._outage:
            self._outage.cancel()
            self._outage = None
        if not connected:
            if self.receiver:
                self.group.receiver_reset(self.receiver)
            self._outage = self.hass.loop.call_later(60, self._lost)
        self.notify()

    @callback
    def _lost(self) -> None:
        self._outage = None
        self.rf = Estimate()
        self.status_provenance = None
        self._invalidate_control()
        self.group.external_change()
        self.notify()

    def _receiver_leader(self) -> Tree | None:
        return next(
            (
                tree
                for tree in self.manager.trees.values()
                if tree.group is self.group
                and tree.receiver == self.receiver
                and tree.rx_online
                and not tree.closing
            ),
            None,
        )

    @callback
    def _receive(self, signal: RadioFrequencyReceivedSignal) -> None:
        if signal.modulation != ModulationType.OOK or not self.receiver:
            return
        # Entries sharing an RX binding each own a decoder. Elect one per
        # identity/binding so one callback train is applied once across the group.
        frames = self._decoder.feed(signal.timings, self.clock.now())
        _LOGGER.debug(
            "Tree %s receiver=%s decoded=%s partial=%d",
            self.entry_id,
            self.receiver,
            frames,
            len(self._decoder.frame),
        )
        if frames and self._receiver_leader() is self:
            for press in frames:
                if press.model == self.model:
                    self.manager.remote(self.receiver, press)

    def _power_changed(self, on: bool | None, elapsed: float | None, internal: bool) -> None:
        _LOGGER.debug(
            "Tree %s supply=%s after conservative elapsed=%s s internal=%s",
            self.entry_id,
            on,
            elapsed,
            internal,
        )
        if self._starting:
            return
        if not internal:
            self.external_revision += 1
            self.isolated_by = None
            self._invalidate_control()
            self.group.external_change()
            if self.in_flight:
                self.rf.uncertain_command(self.model, self.in_flight)
                self.partial_accounted = True
            self.status_provenance = None
        if on is None:
            self.rf = Estimate()
        elif on:
            self.status_provenance = None
            if elapsed is None:
                self.rf = Estimate()
            elif round(elapsed * 1e9) >= self.supply.reset * 1_000_000:
                self.rf.reset_ac(self.model)
            else:
                reset = replace(self.rf)
                reset.reset_ac(self.model)
                self.rf.merge(reset)
            if not internal:
                # A sibling switched back on during a local burst might catch
                # its tail. Its own reset estimate precedes that possible command.
                for sibling in self.manager.trees.values():
                    if sibling is not self and sibling.model == self.model and sibling.in_flight:
                        self.rf.uncertain_command(self.model, sibling.in_flight)
                self.desired = self.rf.power
                if self.rf.mode:
                    self.effect = self.rf.mode
        elif not internal:
            self.desired = False
        self.notify()

    def override(self, service: str) -> None:
        self.external_revision += 1
        self.isolated_by = None
        self._invalidate_control()
        self.group.external_change()
        if service == "turn_off" and self.plug and self.plug.on is False:
            self.desired = False
        self.notify()

    def _invalidate_control(self) -> None:
        self._control_revision += 1
        self.pending_control = None

    def restoration_failed(self) -> None:
        """Reconcile established light power with the observed supply after isolation."""
        assert self.plug is not None
        if self.plug.on is not True:
            self.desired = self.plug.on
        self.status_provenance = "interrupted"

    @property
    def receptive(self) -> bool:
        return (
            not self.plug
            or self.plug.on is not False
            or self.clock.now() < self.plug.deadline(self.supply.discharge)
        )

    def remote(self, cmd: Command, *, ambiguous: bool = False) -> None:
        if not self.receptive:
            return
        if self.plug and (
            self.plug.on is not True or self.clock.now() < self.plug.deadline(self.supply.startup)
        ):
            ambiguous = True
        local_first = replace(self.rf)
        if self.in_flight:
            local_first.apply(self.model, self.in_flight)
        if ambiguous:
            self.rf.uncertain_command(self.model, cmd)
            local_first.uncertain_command(self.model, cmd)
        else:
            self.rf.apply(self.model, cmd)
            local_first.apply(self.model, cmd)
        if self.in_flight:
            self.rf.uncertain_command(self.model, self.in_flight)
            self.rf.merge(local_first)
            self.partial_accounted = True
        if cmd not in (Command.UP, Command.DOWN):
            self._invalidate_control()
            if not (self.plug and self.plug.on is False):
                self.desired = self.rf.power
                if self.rf.mode:
                    self.effect = self.rf.mode
        if not ambiguous:
            self.status_provenance = None
        _LOGGER.debug(
            "Tree %s remote %s ambiguous=%s desired=%s RF power=%s mode=%s supply=%s",
            self.entry_id,
            cmd,
            ambiguous,
            self.desired,
            self.rf.power,
            self.rf.mode,
            self.plug.on if self.plug else None,
        )
        self.notify()

    async def _send(
        self, op: Operation, cmd: Command, needed: Callable[[], bool] | None = None
    ) -> None:
        await op.isolate()
        burst = encode(self.model, cmd)
        submitted = False

        def check() -> None:
            if not submitted and needed and not needed():
                raise _BrightnessChanged
            op.check(allow_stopping=submitted and needed is not None)
            if self.plug and self.plug.on is not True:
                raise error("plug_unavailable")

        def started() -> None:
            nonlocal submitted
            submitted = True
            self.group.brightness_wait = None
            self.in_flight = cmd
            self.partial_accounted = False
            self.group.echo[cmd] = float("inf")
            _LOGGER.debug("Transmitting %s %s, burst %d us", self.model, cmd, burst.duration)

        def deadlines(complete: float, ready: float) -> None:
            self.group.ready = max(self.group.ready, ready)
            self.group.echo[cmd] = complete + burst.period / 1e6

        async def transmit() -> None:
            deadline = self.group.ready
            if self.plug:
                deadline = max(deadline, self.plug.deadline(self.supply.startup))
            await self.clock.until(deadline)
            await self.radio.send(self.model, burst, check, started, deadlines)

        try:
            if needed:
                check()
                # Only pre-submission waits are cancellable. started() clears the
                # handle before the provider receives the waveform.
                wait = asyncio.create_task(transmit(), eager_start=False)
                self.group.brightness_wait = wait
                try:
                    await wait
                except asyncio.CancelledError:
                    if not submitted:
                        check()
                    raise
                finally:
                    self.group.brightness_wait = None
            else:
                await transmit()
            check()
        except BaseException:
            if submitted and not self.partial_accounted:
                self.rf.uncertain_command(self.model, cmd)
                self.notify()
            raise
        finally:
            self.in_flight = None
        self.rf.apply(self.model, cmd)
        self.status_provenance = None
        self.notify()

    async def _energize(self, op: Operation, *, full_reset: bool) -> None:
        plug = self.plug
        if not plug or plug.on is None:
            raise error("plug_unavailable")
        if not plug.on:
            if full_reset or plug.delay_ms:
                await self.clock.until(plug.deadline(self.supply.reset if full_reset else 0))
            op.check()
            await plug.set(True)
        op.check()

    async def _reset(self, op: Operation) -> None:
        assert self.plug is not None
        op.check()
        await self.plug.set(False)
        await self._energize(op, full_reset=True)
        await self.clock.until(self.plug.deadline(self.supply.startup))
        op.check()

    async def _sync(self, op: Operation, *, reset_done: bool = False) -> None:
        if not self.plug:
            raise error("sync_required")
        self.syncing = True
        self.notify()
        await op.isolate()
        if not reset_done:
            await self._reset(op)
        if self.model == Model.PDT015:
            await self._send(op, Command.WHITE)
        else:
            for _ in range(4):
                await self._send(op, Command.NEXT)
                await self._reset(op)
            self.rf.power, self.rf.mode = True, Mode.FADING_MIXED

    def _mode_established(self, mode: Mode) -> bool:
        return (
            self.rf.power is True
            and self.rf.mode == mode
            and (self.plug is None or self.plug.on is True)
        )

    def _queue_brightness(self, mode: Mode, level: int) -> None:
        if any(
            tree is not self and tree.group is self.group and tree.pending_brightness is not None
            for tree in self.manager.trees.values()
        ):
            self._prioritize_control()
        target = BrightnessTarget(mode, level, self.group.power_generation, self.group.revision)
        previous = self.pending_brightness
        if previous == target:
            return
        # A compatible slider update inherits the ongoing recovery, even if
        # saturation already established an endpoint for the old target.
        if (
            previous is not None
            and self._brightness_recovery is previous
            and previous.mode == mode
            and previous.generation == target.generation
            and previous.revision == target.revision
        ):
            self._brightness_recovery = target
        else:
            self._brightness_recovery = None
        self.pending_brightness = target
        self.group.wake_brightness()
        self.notify()
        if self._brightness_task is None:
            self._brightness_task = self.hass.async_create_background_task(
                self._run_brightness(),
                f"{DOMAIN} brightness for {self.entry_id}",
                eager_start=False,
            )

    async def _run_brightness(self) -> None:
        target: BrightnessTarget | None = None

        async def adjust(op: Operation) -> None:
            nonlocal target
            while (latest := self.pending_brightness) is not None:
                if latest.generation != self.group.power_generation:
                    self.pending_brightness = None
                    self.notify()
                    return
                if latest.generation != op.power_generation:
                    # A competing control owns the next isolation window.
                    return
                target = latest
                await self._apply_brightness(op, latest)
                if self.pending_brightness is latest:
                    self.pending_brightness = None
                    self._brightness_recovery = None
                    self.notify()

        try:
            while self.pending_brightness is not None:
                target = self.pending_brightness
                try:
                    await Operation(self).run(adjust, brightness=True)
                except Exception:
                    _LOGGER.warning("Brightness adjustment failed for %s", self.name, exc_info=True)
                    if self.pending_brightness is target:
                        self.pending_brightness = None
                        self._brightness_recovery = None
                        self.notify()
        finally:
            self.pending_brightness = None
            self._brightness_recovery = None
            self._brightness_task = None
            self.notify()

    async def _apply_brightness(self, op: Operation, target: BrightnessTarget) -> None:
        attr = "white" if target.mode == Mode.STEADY_WHITE else "color"
        current = getattr(self.rf, attr)
        saturating = current is None

        def needed() -> bool:
            return (
                not self.closing
                and not op.cancelled
                and self.pending_brightness is target
                and target.generation == self.group.power_generation
            )

        if target.revision != self.group.revision or not self._mode_established(target.mode):
            return
        if saturating:
            self._brightness_recovery = target
        for index, cmd in enumerate(brightness_plan(current, target.level), 1):
            if not needed():
                return
            try:
                await self._send(op, cmd, needed)
            except _BrightnessChanged:
                return
            if saturating and index == 12:
                setattr(self.rf, attr, 1 if cmd == Command.DOWN else 13)
                self.notify()

    async def operate(
        self, action: str, effect: Mode | None = None, *, level: int | None = None
    ) -> None:
        if self.closing:
            raise error("interrupted")
        mode = effect or self.intended_effect
        if self.model == Model.PDT005 or action != "on":
            level = None
        if level is not None and effect is not None and effect not in STEADY:
            level = None
        if level is not None and mode not in STEADY:
            raise error("brightness_fading")

        if action == "on" and not self._control_requests and self._mode_established(mode):
            self.desired, self.effect = True, mode
            if level is not None:
                self._queue_brightness(mode, level)
            else:
                self.notify()
            return

        target = None
        if action in ("on", "off"):
            power = action == "on"
            self._validate_control(power, mode)
            target = ControlTarget(power, mode, self._control_revision)
            self.pending_control = target
            self.notify()
        self._prioritize_control()
        op = Operation(self)

        async def execute(operation: Operation) -> None:
            if target is None:
                await self._operate(operation, action, mode)
                return
            if target.revision != self._control_revision:
                raise error("interrupted")
            before = self._observed_control()
            try:
                await self._operate(operation, action, mode)
            except BaseException:
                if not self.closing and target.revision == self._control_revision:
                    self._reconcile_control(before)
                raise

        self._control_requests += 1
        try:
            await op.run(execute)
        finally:
            self._control_requests -= 1
            if target is not None and self.pending_control is target:
                self.pending_control = None
                self.notify()
        if (
            level is not None
            and not self.closing
            and op.power_generation == self.group.power_generation
            and op.revision == self.group.revision
        ):
            self._queue_brightness(mode, level)

    def _validate_control(self, power: bool, mode: Mode) -> None:
        if self.plug and self.plug.on is None:
            raise error("plug_unavailable")
        if self._control_requests or (self.plug and (not power or not self.plug.on)):
            # A preceding operation or AC transition can change the RF plan.
            return
        try:
            if not plan(self.model, self.rf, power, mode):
                return
        except NeedsSync:
            if not self.plug:
                raise error("sync_required") from None
        if not self.tx_online:
            raise error("transmitter_unusable")
        self.manager.siblings(self)

    def _observed_control(self) -> tuple[bool | None, Mode | None, bool | None]:
        return self.rf.power, self.rf.mode, self.plug.on if self.plug else None

    def _reconcile_control(self, before: tuple[bool | None, Mode | None, bool | None]) -> None:
        power, mode, supply = self._observed_control()
        if before == (power, mode, supply):
            return
        self.desired = supply if self.plug and supply is not True else power
        if self.desired and mode is not None:
            self.effect = mode

    def _prioritize_control(self) -> None:
        self.group.prioritize_power()
        for tree in self.manager.trees.values():
            if tree.group is self.group and tree.pending_brightness is not None:
                tree.pending_brightness = None
                tree.notify()

    async def _operate(self, op: Operation, action: str, mode: Mode) -> None:
        if action == "off" and self.plug:
            await self.plug.set(False)
            op.check()
            self.desired = False
            return
        if action == "automatic":
            await self._sync(op)
            assert self.rf.mode
            self.desired, self.effect = True, self.rf.mode
            return
        reset_done = False
        if self.plug:
            # A known RF-on tree retains its active mode whether a quick
            # interruption resets it or leaves the receiver running.
            full_reset = self.rf.power is not True
            reset_done = self.plug.on is False and full_reset
            await self._energize(op, full_reset=full_reset)
        if action == "manual":
            await self._send(op, Command.TOGGLE if self.model == Model.PDT015 else Command.NEXT)
            self.rf.power = self.desired = False
            if self.model != Model.PDT015:
                self.rf.mode = Mode.FADING_MIXED
            return
        power = action == "on"
        try:
            commands = plan(self.model, self.rf, power, mode)
        except NeedsSync:
            await self._sync(op, reset_done=reset_done)
            commands = plan(self.model, self.rf, power, mode)
        for cmd in commands:
            await self._send(op, cmd)
        if power:
            self.effect = mode
        self.desired = power
        self.notify()

    def begin_close(self) -> None:
        self.closing = True
        pending_brightness = self.pending_brightness is not None
        pending_control = self.pending_control is not None
        self.pending_control = self.pending_brightness = None
        if pending_brightness:
            self.group.wake_brightness()
        if pending_control or pending_brightness:
            self.notify()

    async def set_plug_delay(self, value: float) -> None:
        """Persist and apply relay timing between physical operations in this group."""
        if not 0 <= value <= 10000 or value % 100:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="invalid_smart_plug_delay"
            )
        delay = int(value)
        async with self.group.lock:
            if (
                self.closing
                or not self.plug
                or self._entry.data.get("smart_plug") != self.plug_uuid
            ):
                raise error("plug_unavailable")
            if delay == self.plug_delay_ms:
                return
            self.hass.config_entries.async_update_entry(
                self._entry, data={**self._entry.data, "smart_plug_delay": delay}
            )
            self.plug_delay_ms = self.plug.delay_ms = delay
            self.notify()

    async def close(self) -> None:
        self.begin_close()
        if self._brightness_task:
            await asyncio.wait((self._brightness_task,))
        async with self.group.lock:
            self._cleanup.close()
            if self.receiver and self._receiver_leader() is None:
                self.group.receiver_reset(self.receiver)
            if self._outage:
                self._outage.cancel()
            await self._store.async_save(self.snapshot())
