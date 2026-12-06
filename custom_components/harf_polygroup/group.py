"""Serialize physical operations and protect shared fixed-address receivers."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from contextlib import ExitStack
from typing import TYPE_CHECKING
from uuid import uuid4

from homeassistant.core import HomeAssistant

from .native import DOMAIN, Clock, Transmitter, error
from .protocol import Command, Model, encode

if TYPE_CHECKING:
    from .tree import Tree

_LOGGER = logging.getLogger(__name__)


class Group:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.revision = 0
        self.ready = 0.0
        self.echo: dict[Command, float] = {}
        self.observation: tuple[str, Command, float] | None = None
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

    def remote(self, source: str, model: Model, cmd: Command) -> None:
        group = self.groups[model]
        now = self.clock.now()
        if now <= group.echo.get(cmd, float("-inf")):
            return
        # A second configured receiver may report the very same press.
        prev = group.observation
        if prev and prev[0] != source and prev[1] == cmd and now - prev[2] < 0.18:
            return
        group.observation = source, cmd, now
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
                await plug.set(False)
        for sibling in siblings:
            plug = sibling.plug
            assert plug is not None
            await self.tree.clock.until(plug.deadline(sibling.supply.discharge))
        self.isolated = True
        self.check()

    async def finish(self) -> None:
        failure = None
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
                    await plug.set(True)
                    await self.tree.clock.until(plug.deadline(sibling.supply.startup))
            except Exception as exc:
                failure = exc
                _LOGGER.exception(
                    "Failed to restore temporarily isolated tree %s", sibling.entry_id
                )
        if failure:
            raise error("restore_failed") from failure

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
                    finally:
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
