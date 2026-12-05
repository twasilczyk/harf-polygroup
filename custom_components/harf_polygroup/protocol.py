"""Measured Polygroup OOK waveforms. All pulse durations are in microseconds."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class Model(StrEnum):
    PDT015 = "PDT-015-08"
    PDT002 = "PDT-002-29V"
    PDT005 = "PDT-005-3V"


class Mode(StrEnum):
    STEADY_WHITE = "steady_white"
    FADING_WHITE = "fading_white"
    STEADY_COLOR = "steady_color"
    FADING_COLOR = "fading_color"
    FADING_MIXED = "fading_mixed"


class Command(StrEnum):
    TOGGLE = "toggle"
    NEXT = "next"
    WHITE = "steady_white"
    FADE_WHITE = "fading_white"
    COLOR = "steady_color"
    FADE_COLOR = "fading_color"
    MIXED = "fading_mixed"
    UP = "up"
    DOWN = "down"


@dataclass(frozen=True)
class Profile:
    address: int
    frequency: int
    commands: dict[Command, int]
    header: int
    header_low: int
    mark: int
    zero: int
    one: int
    stop: int
    gap: int
    oem: int
    max_safe: int
    cooldown: int


PROFILES = {
    Model.PDT015: Profile(
        0x1012,
        433895000,
        {
            Command.TOGGLE: 0xFF,
            Command.WHITE: 0x66,
            Command.FADE_WHITE: 0xAA,
            Command.COLOR: 0x55,
            Command.FADE_COLOR: 0x99,
            Command.MIXED: 0xDD,
            Command.DOWN: 0x44,
            Command.UP: 0x88,
        },
        9898,
        5926,
        1011,
        575,
        1796,
        1010,
        10131,
        5,
        5,
        445000,
    ),
    Model.PDT002: Profile(
        0x0738,
        433929360,
        {
            Command.NEXT: 0x0C,
            Command.DOWN: 0x0A,
            Command.UP: 0x0B,
        },
        15129,
        10094,
        1013,
        1006,
        2014,
        1013,
        21179,
        6,
        7,
        870000,
    ),
    Model.PDT005: Profile(
        0x55AA,
        433980000,
        {Command.NEXT: 0x0C},
        14777,
        9851,
        987,
        993,
        1980,
        987,
        20682,
        7,
        6,
        735000,
    ),
}
REPETITION_MARGIN = 1
COOLDOWN_MARGIN_FRAMES = 1


@dataclass(frozen=True)
class Burst:
    pulses: tuple[int, ...]
    period: int
    duration: int
    silence: int


def encode(model: Model, command: Command) -> Burst:
    profile = PROFILES[model]
    if (
        min(
            profile.header,
            profile.header_low,
            profile.mark,
            profile.zero,
            profile.one,
            profile.stop,
            profile.gap,
            profile.cooldown,
        )
        <= 0
    ):
        raise ValueError("Pulse durations and cooldown must be positive")
    code = profile.commands[command]
    word = profile.address << 16 | code << 8 | (code ^ 255)
    frame = [profile.header, -profile.header_low]
    for bit in range(31, -1, -1):
        frame.extend((profile.mark, -(profile.one if word & (1 << bit) else profile.zero)))
    frame.append(profile.stop)
    repeats = min(profile.oem, profile.max_safe - REPETITION_MARGIN)
    if repeats < 1:
        raise ValueError("Invalid RF profile")
    period = sum(map(abs, frame)) + profile.gap
    pulses = tuple((frame + [-profile.gap]) * (repeats - 1) + frame)
    duration = sum(map(abs, pulses))
    silence = profile.cooldown + COOLDOWN_MARGIN_FRAMES * period - duration
    if silence < 0:
        raise ValueError("Burst exceeds receiver command interval")
    return Burst(pulses, period, duration, silence)


def _matches(actual: int, expected: int) -> bool:
    return abs(actual - expected) <= abs(expected) * 0.22


def _decode(frame: list[int]) -> tuple[Model, Command] | None:
    for model, p in PROFILES.items():
        if not (
            _matches(frame[0], p.header)
            and _matches(frame[1], -p.header_low)
            and _matches(frame[-1], p.stop)
        ):
            continue
        word = 0
        for i in range(2, 66, 2):
            if not _matches(frame[i], p.mark):
                break
            one = _matches(frame[i + 1], -p.one)
            if not one and not _matches(frame[i + 1], -p.zero):
                break
            word = (word << 1) | one
        else:
            code = (word >> 8) & 255
            if word >> 16 == p.address and (word & 255) == code ^ 255:
                for command, value in p.commands.items():
                    if code == value:
                        return model, command
    return None


class Decoder:
    """Assemble complete frames and collapse only contiguous repeat trains."""

    def __init__(self) -> None:
        self.frame: list[int] = []
        self.last: tuple[Model, Command] | None = None
        self.count = 0
        self.last_header = 0
        self.last_callback = float("-inf")
        self.gap = False
        self.preamble_mark = False

    def reset(self) -> None:
        self.frame.clear()
        self.last = None
        self.count = 0
        self.gap = False
        self.preamble_mark = False

    def feed(self, pulses: Iterable[int], now: float) -> list[tuple[Model, Command]]:
        if now - self.last_callback > 0.19:
            self.reset()
        self.last_callback = now
        result: list[tuple[Model, Command]] = []
        for pulse in pulses:
            if self.preamble_mark and _matches(pulse, -20682):
                # The PDT005 leading pair identifies another OEM button press,
                # even when callback timestamps do not expose the idle interval.
                self.reset()
                continue
            self.preamble_mark = _matches(pulse, 560) and len(self.frame) in (0, 66)
            if pulse >= 7000:
                self.frame = [pulse]
            elif self.frame:
                self.frame.append(pulse)
                if len(self.frame) == 67:
                    decoded = _decode(self.frame)
                    first_header = self.frame[0]
                    self.frame.clear()
                    if decoded:
                        if (
                            decoded != self.last
                            or not self.gap
                            or (
                                decoded[0] == Model.PDT002
                                and first_header < 13500
                                and first_header < self.last_header * 0.89
                            )
                            or self.count >= PROFILES[decoded[0]].oem
                        ):
                            result.append(decoded)
                            self.count = 0
                        self.last = decoded
                        self.last_header = first_header
                        self.count += 1
                        # Native receivers may strip the idle interval between callbacks.
                        self.gap = True
            elif pulse < 0 and self.last:
                self.gap = _matches(pulse, -PROFILES[self.last[0]].gap)
        return result
