"""Desired state, receiver estimates and physical operations for one config entry."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict, dataclass, replace
from typing import Any

from homeassistant.components.radio_frequency import ModulationType, RadioFrequencyReceivedSignal
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, State, callback
from homeassistant.helpers.storage import Store

from .group import Manager, Operation
from .native import DOMAIN, Plug, error, listen, online, transmitters, watch
from .profiles import DEFAULT_SUPPLY, SUPPLIES
from .protocol import Command, Decoder, Mode, Model, encode
from .state import STEADY, Estimate, NeedsSync, brightness_plan, plan

_LOGGER = logging.getLogger(__name__)


@dataclass
class Brightness:
    enabled: bool = False
    level: int = 13


class _BrightnessChanged(Exception):
    """A newer request superseded an adjustment before RF submission."""


class Tree:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, manager: Manager) -> None:
        self.hass, self.manager, self.entry_id = hass, manager, entry.entry_id
        self.name = entry.title
        self.model = Model(entry.data["model"])
        self.group, self.clock = manager.groups[self.model], manager.clock
        self.radio = manager.radio(entry.data["transmitter"])
        self.receiver: str | None = entry.data.get("receiver")
        self.plug_uuid: str | None = entry.data.get("smart_plug")
        self.supply = SUPPLIES[entry.data.get("power_supply", DEFAULT_SUPPLY[self.model])]
        self.plug: Plug | None = None
        self.external_revision = 0
        self.tx_online = False
        self.rx_online: bool | None = None
        self.closing = False
        self.syncing = False
        self.status = "unknown"
        self.desired: bool | None = None
        self.effect = Mode.STEADY_WHITE
        self.rf = Estimate()
        self.in_flight: Command | None = None
        self.partial_accounted = False
        self.brightness = {m: Brightness() for m in STEADY}
        self._store = Store[dict[str, Any]](hass, 1, f"{DOMAIN}.{self.entry_id}")
        self._cleanup = ExitStack()
        self.listeners: set[Callable[[], None]] = set()
        self._decoder = Decoder()
        self._outage: asyncio.TimerHandle | None = None
        self._starting = True

    def snapshot(self) -> dict[str, Any]:
        safe_off = None
        if (
            self.plug
            and self.clock.now() >= self.plug.since + self.supply.discharge / 1000
            and (token := self.plug.off_state_token)
        ):
            safe_off = {
                "session": self.manager.session_id,
                "plug": self.plug.uuid,
                "state": token,
                "since": self.plug.since,
                "supply": asdict(self.supply),
            }
        return {
            "power": self.desired,
            "mode": self.effect,
            "inferred": asdict(self.rf),
            "safe_off": safe_off,
            "brightness": {m: asdict(b) for m, b in self.brightness.items()},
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
        for mode, setting in self.brightness.items():
            stored = saved.get("brightness", {}).get(mode, {})
            setting.enabled = stored.get("enabled") is True
            level = stored.get("level")
            if type(level) is int and 1 <= level <= 13:
                setting.level = level
        if self.plug_uuid:
            self.plug = Plug(self.hass, self.plug_uuid, self.clock, self._power_changed)
            self._cleanup.callback(self.plug.stop)
            # Only a continuously discharged supply in this HA session excludes
            # unseen RF or AC changes. Wall-clock time alone cannot prove this.
            evidence = saved.get("safe_off") or {}
            if (
                evidence.get("session") == self.manager.session_id
                and evidence.get("plug") == self.plug_uuid
                and self.plug.off_state_token
                and evidence.get("state") == self.plug.off_state_token
                and evidence.get("supply") == asdict(self.supply)
            ):
                self.plug.since = evidence["since"]
                stored = saved["inferred"]
                self.rf = Estimate(
                    stored["power"],
                    Mode(stored["mode"]) if stored["mode"] else None,
                    stored["white"],
                    stored["color"],
                )
                self.status = "restored"
        self._cleanup.callback(watch(self.hass, self.radio.uuid, self._tx_changed))
        if self.receiver:
            self._cleanup.callback(
                listen(self.hass, self.receiver, self._receive, self._connection)
            )
        self._starting = False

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
            self._outage = self.hass.loop.call_later(60, self._lost)
        self.notify()

    @callback
    def _lost(self) -> None:
        self._outage = None
        self.rf = Estimate()
        self.status = "unknown"
        self.group.revision += 1
        self.notify()

    @callback
    def _receive(self, signal: RadioFrequencyReceivedSignal) -> None:
        if signal.modulation != ModulationType.OOK or not self.receiver:
            return
        # Entries sharing an RX binding each own a decoder. Elect one per
        # identity/binding so one callback train is applied once across the group.
        for model, cmd in self._decoder.feed(signal.timings, self.clock.now()):
            if model != self.model:
                continue
            leader = next(
                (
                    t
                    for t in self.manager.trees.values()
                    if t.model == model
                    and t.receiver == self.receiver
                    and t.rx_online
                    and not t.closing
                ),
                None,
            )
            if leader is self:
                self.manager.remote(self.receiver, model, cmd)

    def _power_changed(self, on: bool | None, elapsed: float, internal: bool) -> None:
        _LOGGER.debug(
            "Tree %s supply=%s after %.3fs internal=%s", self.entry_id, on, elapsed, internal
        )
        if self._starting:
            if on is False:
                self.desired = False
            return
        if not internal:
            self.external_revision += 1
            self.group.revision += 1
            if self.in_flight:
                self.rf.uncertain_command(self.model, self.in_flight)
                self.partial_accounted = True
        if on is None:
            self.rf = Estimate()
        elif on:
            if round(elapsed * 1e9) >= self.supply.reset * 1_000_000:
                self.rf.reset_ac(self.model)
            else:
                reset = replace(self.rf)
                reset.reset_ac(self.model)
                if elapsed < 0:
                    self.rf = Estimate()
                else:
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
        self.group.revision += 1
        if service == "turn_off" and self.plug and self.plug.on is False:
            self.desired = False
            self.notify()

    @property
    def receptive(self) -> bool:
        return (
            not self.plug
            or self.plug.on is not False
            or self.clock.now() < self.plug.since + self.supply.discharge / 1000
        )

    def remote(self, cmd: Command, *, ambiguous: bool = False) -> None:
        if not self.receptive:
            return
        if self.plug:
            elapsed = self.clock.now() - self.plug.since
            if self.plug.on is not True or elapsed < self.supply.startup / 1000:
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
        if cmd not in (Command.UP, Command.DOWN) and not (self.plug and self.plug.on is False):
            self.desired = self.rf.power
            if self.rf.mode:
                self.effect = self.rf.mode
        self.notify()

    async def _send(
        self, op: Operation, cmd: Command, needed: Callable[[], bool] | None = None
    ) -> None:
        await op.isolate()
        burst = encode(self.model, cmd)
        submitted = False

        def check() -> None:
            op.check()
            if self.plug and self.plug.on is not True:
                raise error("plug_unavailable")
            if not submitted and needed and not needed():
                raise _BrightnessChanged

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
                deadline = max(deadline, self.plug.since + self.supply.startup / 1000)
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
                    if not submitted and not needed():
                        raise _BrightnessChanged from None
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
        self.notify()

    async def _energize(self, op: Operation, *, full_reset: bool) -> None:
        plug = self.plug
        if not plug or plug.on is None:
            raise error("plug_unavailable")
        if not plug.on:
            if full_reset:
                await self.clock.until(plug.since + self.supply.reset / 1000)
            op.check()
            await plug.set(True)
        op.check()

    async def _reset(self, op: Operation) -> None:
        assert self.plug is not None
        op.check()
        await self.plug.set(False)
        await self._energize(op, full_reset=True)
        await self.clock.until(self.plug.since + self.supply.startup / 1000)
        op.check()

    async def _sync(self, op: Operation, *, reset_done: bool = False) -> None:
        if not self.plug:
            raise error("sync_required")
        self.syncing = True
        self.status = "synchronizing"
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

    async def _enforce(self, op: Operation, mode: Mode) -> None:
        if self.model == Model.PDT005 or mode not in STEADY:
            return
        setting = self.brightness[mode]
        if not setting.enabled:
            return
        attr = "white" if mode == Mode.STEADY_WHITE else "color"
        target = setting.level

        def needed() -> bool:
            return (
                op.power_generation == self.group.power_generation
                and setting.enabled
                and setting.level == target
            )

        for index, cmd in enumerate(brightness_plan(getattr(self.rf, attr), target), 1):
            if not needed():
                return
            try:
                await self._send(op, cmd, needed)
            except _BrightnessChanged:
                return
            if index == 12 and getattr(self.rf, attr) is None:
                setattr(self.rf, attr, 1 if cmd == Command.DOWN else 13)

    async def configure_brightness(
        self, mode: Mode, *, level: int | None = None, enabled: bool | None = None
    ) -> None:
        setting = self.brightness[mode]
        if level is not None:
            setting.level = level
        if enabled is not None:
            setting.enabled = enabled
        self.notify()

        def active() -> bool:
            return (
                setting.enabled
                and self.rf.power is True
                and self.rf.mode == mode
                and (self.plug is None or self.plug.on is True)
            )

        if active():

            async def apply(op: Operation) -> None:
                if active():
                    await self._enforce(op, mode)

            await Operation(self).run(apply)

    async def operate(self, action: str, effect: Mode | None = None) -> None:
        if action in ("on", "off"):
            self.group.prioritize_power()

        async def execute(op: Operation) -> None:
            await self._operate(op, action, effect or self.effect)

        await Operation(self).run(execute)

    async def _operate(self, op: Operation, action: str, mode: Mode) -> None:
        if action == "off" and self.plug:
            await self.plug.set(False)
            self.desired = False
            return
        if action == "automatic":
            await self._sync(op)
            assert self.rf.mode
            self.desired, self.effect = True, self.rf.mode
            await self._enforce(op, self.effect)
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
            if power and self.rf.power and self.rf.mode is not None and self.rf.mode != mode:
                await self._enforce(op, self.rf.mode)
        if power:
            self.effect = mode
        self.desired = power
        self.notify()
        if power:
            await self._enforce(op, mode)

    async def close(self) -> None:
        self.closing = True
        self.group.revision += 1
        async with self.group.lock:
            self._cleanup.close()
            if self._outage:
                self._outage.cancel()
            await self._store.async_save(self.snapshot())
