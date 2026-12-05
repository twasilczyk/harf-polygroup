"""Receiver memory and command planning without Home Assistant dependencies."""

from dataclasses import dataclass, replace

from .protocol import Command, Mode, Model

MODES = tuple(Mode)
STEADY = (Mode.STEADY_WHITE, Mode.STEADY_COLOR)


class NeedsSync(Exception):
    """A relative command cannot safely establish the requested state."""


@dataclass
class Estimate:
    power: bool | None = None
    mode: Mode | None = None  # Remembered active mode, including while RF is OFF.
    white: int | None = None
    color: int | None = None

    def reset_ac(self, model: Model) -> None:
        if model != Model.PDT015 and self.power is not True:
            if self.power is False or self.mode == Mode.FADING_MIXED:
                self.mode = Mode.FADING_MIXED
            else:
                self.mode = None
        self.power = True

    def apply(self, model: Model, cmd: Command) -> None:
        if cmd == Command.TOGGLE:
            if self.power is not None:
                self.power = not self.power
        elif cmd == Command.NEXT:
            if self.power is False:
                self.power, self.mode = True, Mode.STEADY_WHITE
            elif self.power is True and self.mode is not None:
                if self.mode == Mode.FADING_MIXED:
                    self.power = False
                else:
                    self.mode = MODES[MODES.index(self.mode) + 1]
            else:
                self.power = self.mode = None
        elif cmd in (Command.UP, Command.DOWN):
            if self.power is False or (self.mode is not None and self.mode not in STEADY):
                return
            for mode, attr in zip(STEADY, ("white", "color"), strict=True):
                value = getattr(self, attr)
                if self.mode in (mode, None) and value is not None:
                    level = max(1, min(13, value + (1 if cmd == Command.UP else -1)))
                    certain = self.power is True and self.mode == mode
                    setattr(self, attr, level if certain or level == value else None)
        elif self.power is True:
            self.mode = Mode(cmd.value)
        elif self.power is None and self.mode != cmd.value:
            self.mode = None

    def merge(self, other: Estimate) -> None:
        """Retain only properties common to both possible outcomes."""
        for key in ("power", "mode", "white", "color"):
            if getattr(self, key) != getattr(other, key):
                setattr(self, key, None)

    def uncertain_command(self, model: Model, cmd: Command) -> None:
        changed = replace(self)
        changed.apply(model, cmd)
        self.merge(changed)


def plan(model: Model, state: Estimate, power: bool, mode: Mode) -> list[Command]:
    if state.power is None:
        raise NeedsSync
    if not power and not state.power:
        return []
    if model == Model.PDT015:
        commands = [] if state.power == power else [Command.TOGGLE]
        if power and state.mode != mode:
            commands.append(Command(mode.value))
        return commands
    current = replace(state)
    commands = []
    for _ in range(6):
        if current.power == power and (not power or current.mode == mode):
            return commands
        if current.power and current.mode is None:
            raise NeedsSync
        current.apply(model, Command.NEXT)
        commands.append(Command.NEXT)
    raise NeedsSync


def brightness_plan(current: int | None, target: int) -> list[Command]:
    if not 1 <= target <= 13:
        raise ValueError("Brightness must be between 1 and 13")
    commands: list[Command] = []
    if current is None:
        current = 1 if target <= 7 else 13
        commands.extend([Command.DOWN if current == 1 else Command.UP] * 12)
    return commands + [Command.UP if target > current else Command.DOWN] * abs(target - current)
