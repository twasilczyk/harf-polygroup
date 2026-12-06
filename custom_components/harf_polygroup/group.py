"""Serialize physical operations and protect shared fixed-address receivers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import uuid4

from homeassistant.core import HomeAssistant

from .native import DOMAIN, Clock, Transmitter, error
from .protocol import Command, Model, Press, encode, repeat_offset, repeat_period, repeat_slots

if TYPE_CHECKING:
    from .tree import Tree

_LOGGER = logging.getLogger(__name__)


@dataclass
class Observation:
    press: Press
    sources: set[str]

    def matches(self, source: str, press: Press, period: float, slots: int) -> bool:
        if source in self.sources or press.command != self.press.command:
            return False
        slot = repeat_offset(press.first_at - self.press.first_at, period)
        if press.marked:
            return slot == 0
        return slot is not None and 0 <= slot < slots


class Group:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.revision = 0
        self.ready = 0.0
        self.echo: dict[Command, float] = {}
        self.observations: list[Observation] = []
        self.power_generation = 0
        self.brightness_wait: asyncio.Task[None] | None = None

    def prioritize_power(self) -> None:
        self.power_generation += 1
        self.wake_brightness()

    def external_change(self) -> None:
        self.revision += 1
        self.wake_brightness()

    def wake_brightness(self) -> None:
        """Cancel only an unsent RF command's wait."""
        if self.brightness_wait:
            self.brightness_wait.cancel()

    def duplicate(self, source: str, press: Press, now: float) -> bool:
        period, slots = repeat_period(press.model), repeat_slots(press.model)
        # Keep only starts that could still have repeats. A receiver callback
        # can include more than one explicitly framed press.
        self.observations = [
            observation
            for observation in self.observations
            if now - observation.press.first_at <= slots * period
        ]
        for observation in self.observations:
            if observation.matches(source, press, period, slots):
                observation.sources.add(source)
                _LOGGER.debug("RX correlated receiver=%s with %s press", source, observation.press)
                return True
        self.observations.append(Observation(press, {source}))
        return False

    def receiver_reset(self, source: str) -> None:
        """Allow a fresh decoder to rejoin a train already observed by this binding."""
        for observation in self.observations:
            observation.sources.discard(source)


class Manager:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self.clock = Clock()
        self.session_id = uuid4().hex
        self.trees: dict[str, Tree] = {}
        self.groups = {m: Group() for m in Model}
        self.radios: dict[str, Transmitter] = {}

    def radio(self, uuid: str) -> Transmitter:
        if uuid not in self.radios:
            self.radios[uuid] = Transmitter(self.hass, uuid, self.clock)
        return self.radios[uuid]

    def siblings(self, tree: Tree) -> list[Tree]:
        siblings = []
        for entry in self.hass.config_entries.async_entries(DOMAIN, include_ignore=False):
            if entry.data["model"] != tree.model or entry.entry_id == tree.entry_id:
                continue
            sibling = self.trees.get(entry.entry_id)
            if not sibling or sibling.closing or not sibling.plug or sibling.plug.on is None:
                raise error("isolation_failed")
            siblings.append(sibling)
        return siblings

    def remote(self, source: str, press: Press) -> None:
        model, cmd = press.model, press.command
        group = self.groups[model]
        now = self.clock.now()
        if now <= group.echo.get(cmd, float("-inf")):
            return
        # A second configured receiver may report the very same press.
        if group.duplicate(source, press, now):
            return
        group.external_change()
        burst = encode(model, cmd)
        group.ready = max(group.ready, now + (burst.duration + burst.silence) / 1e6)
        receptive = [t for t in self.trees.values() if t.model == model and t.receptive]
        for tree in receptive:
            tree.remote(cmd, ambiguous=len(receptive) > 1)


class Operation:
    def __init__(self, tree: Tree) -> None:
        self.tree = tree
        self.group = tree.group
        self.revision = self.group.revision
        self.power_generation = self.group.power_generation
        self.cancelled = False
        self.isolated = False
        self.restore: list[tuple[Tree, int]] = []
        self.watchers = ExitStack()

    def check(self, *, allow_stopping: bool = False) -> None:
        if self.revision != self.group.revision or (
            not allow_stopping and (self.cancelled or self.tree.closing)
        ):
            raise error("interrupted")
        if self.isolated:
            for sibling in self.tree.manager.siblings(self.tree):
                plug = sibling.plug
                if (
                    not plug
                    or plug.on is not False
                    or self.tree.clock.now() < plug.deadline(sibling.supply.discharge)
                ):
                    raise error("isolation_failed")

    async def isolate(self) -> None:
        self.check()
        if self.isolated:
            return
        siblings = self.tree.manager.siblings(self.tree)
        for sibling in siblings:
            self.check()
            plug = sibling.plug
            assert plug is not None
            self.watchers.callback(plug.watch_requests(sibling.override))
            if plug.on:
                _LOGGER.debug("Isolating %s for %s", sibling.entry_id, self.tree.entry_id)
                if sibling.desired is not False and sibling.rf.power is not False:
                    self.restore.append((sibling, sibling.external_revision))
                    sibling.isolated_by = self
                await plug.set(False)
        for sibling in siblings:
            plug = sibling.plug
            assert plug is not None
            await self.tree.clock.until(plug.deadline(sibling.supply.discharge))
        self.isolated = True
        self.check()

    async def finish(self) -> None:
        failures: list[Exception] = []
        cancellation = None
        for sibling, revision in reversed(self.restore):
            plug = sibling.plug
            assert plug is not None
            try:
                await self.tree.clock.until(plug.deadline(sibling.supply.reset))
                if plug.on is None:
                    raise error("plug_unavailable")
                if sibling.external_revision != revision:
                    continue
                if plug.on is False:
                    try:
                        await plug.set(True)
                    finally:
                        if plug.on is True:
                            await self.tree.clock.until(plug.deadline(sibling.supply.startup))
                    if plug.on is None:
                        raise error("plug_unavailable")
            except Exception as exc:
                failures.append(exc)
                if sibling.external_revision == revision or plug.on is None:
                    sibling.restoration_failed()
                _LOGGER.exception(
                    "Failed to restore isolated tree %s (supply state: %s)",
                    sibling.entry_id,
                    plug.on,
                )
            except asyncio.CancelledError as exc:
                if sibling.external_revision == revision or plug.on is None:
                    sibling.restoration_failed()
                cancellation = exc
            finally:
                if sibling.isolated_by is self:
                    sibling.isolated_by = None
                sibling.notify()
        if cancellation is not None:
            raise cancellation
        if len(failures) == 1:
            raise error("restore_failed") from failures[0]
        if failures:
            raise error("restore_failed") from ExceptionGroup(
                "Sibling restoration failed", failures
            )

    async def run(
        self, action: Callable[[Operation], Awaitable[None]], *, brightness: bool = False
    ) -> None:
        """Bound caller cancellation at command boundaries and join all cleanup."""

        async def execute() -> None:
            async with self.group.lock:
                self.revision = self.group.revision
                try:
                    self.check(allow_stopping=brightness)
                    if self.tree.plug:
                        self.watchers.callback(self.tree.plug.watch_requests(self.tree.override))
                    try:
                        await action(self)
                        self.check(allow_stopping=brightness)
                    except BaseException as primary:
                        try:
                            await self.finish()
                        except Exception, asyncio.CancelledError:
                            primary.add_note(
                                "Sibling restoration also failed. See the integration log."
                            )
                        raise
                    else:
                        await self.finish()
                    if self.revision != self.group.revision or self.cancelled:
                        raise error("interrupted")
                except Exception:
                    if not self.cancelled and not self.tree.closing:
                        self.tree.status_provenance = "interrupted"
                    raise
                finally:
                    self.watchers.close()
                    self.tree.syncing = False
                    self.tree.notify()

        task = self.tree.hass.async_create_task(execute(), "Polygroup physical operation")
        cancellation = None
        while not task.done():
            try:
                # Cancelling this waiter leaves the owned worker running through cleanup.
                await asyncio.wait((task,))
            except asyncio.CancelledError as exc:
                self.cancelled = True
                if brightness and self.tree.pending_brightness is not None:
                    self.group.wake_brightness()
                cancellation = exc
        if cancellation is not None:
            raise cancellation from (None if task.cancelled() else task.exception())
        task.result()
