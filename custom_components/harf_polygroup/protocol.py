"""Measured Polygroup OOK waveforms. All pulse durations are in microseconds."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

_LOGGER = logging.getLogger(__name__)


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


def _decode_payload(model: Model, payload: Sequence[int]) -> Command | None:
    """Validate exactly 32 signed mark/space pairs and the complete command word."""
    if len(payload) != 64:
        return None
    p = PROFILES[model]
    word = 0
    for i in range(0, 64, 2):
        if not _matches(payload[i], p.mark):
            _LOGGER.debug("RX rejected %s data mark at index %d: %d", model, i, payload[i])
            return None
        one = _matches(payload[i + 1], -p.one)
        if not one and not _matches(payload[i + 1], -p.zero):
            _LOGGER.debug("RX rejected %s bit space at index %d: %d", model, i + 1, payload[i + 1])
            return None
        word = (word << 1) | one
    code = (word >> 8) & 255
    if word >> 16 == p.address and (word & 255) == code ^ 255:
        for command, value in p.commands.items():
            if code == value:
                return command
    _LOGGER.debug("RX rejected %s address, command or complement in %08x", model, word)
    return None


def _decode(frame: list[int]) -> tuple[Model, Command] | None:
    decoded = None
    for model, p in PROFILES.items():
        if (
            _matches(frame[0], p.header)
            and _matches(frame[1], -p.header_low)
            and _matches(frame[-1], p.stop)
            and (command := _decode_payload(model, frame[2:-1])) is not None
        ):
            if decoded is not None:
                _LOGGER.debug("RX rejected ambiguous full frame")
                return None
            decoded = model, command
    return decoded


def _idle_space(pulse: int, model: Model) -> bool:
    """Recognize a terminal space longer than any valid payload space."""
    p = PROFILES[model]
    longest = max(p.zero, p.one)
    return -pulse > longest and not _matches(pulse, -longest)


def _decode_delimited(pulses: Sequence[int]) -> tuple[Model, Command] | None:
    """Decode only the two observed whole-callback shapes with missing headers."""
    if len(pulses) == 66:
        model, start = Model.PDT002, 0
    elif len(pulses) == 67 and _matches(pulses[0], -PROFILES[Model.PDT005].header_low):
        model, start = Model.PDT005, 1
    else:
        return None
    if not _idle_space(pulses[-1], model) or not _matches(pulses[-2], PROFILES[model].stop):
        return None
    command = _decode_payload(model, pulses[start:-2])
    return (model, command) if command is not None else None


# Allow delivery jitter around the longest observed repeat interval (~126 ms).
_CALLBACK_GAP = 0.19


class Decoder:
    """Assemble complete frames and collapse only contiguous repeat trains."""

    def __init__(self) -> None:
        self.frame: list[int] = []
        self.last: tuple[Model, Command] | None = None
        self.count = 0
        self.last_header = 0
        self.last_callback = float("-inf")
        self.last_frame_at = float("-inf")
        self.gap = False
        self.preamble_mark = False
        self.pdt005_preamble = False

    def reset(self) -> None:
        self.frame.clear()
        self.last = None
        self.count = 0
        self.last_header = 0
        self.last_frame_at = float("-inf")
        self.gap = False
        self.preamble_mark = False
        self.pdt005_preamble = False

    def _accept(
        self,
        decoded: tuple[Model, Command],
        now: float,
        result: list[tuple[Model, Command]],
        *,
        header: int | None = None,
    ) -> None:
        model, _ = decoded
        if (
            decoded != self.last
            or (model == Model.PDT005 and self.pdt005_preamble)
            or (
                header is not None
                and (
                    not self.gap
                    or (
                        model == Model.PDT002
                        and header < 13500
                        and header < self.last_header * 0.89
                    )
                )
            )
            or (header is None and now - self.last_frame_at > _CALLBACK_GAP)
            or self.count >= PROFILES[model].oem
        ):
            result.append(decoded)
            self.count = 0
        self.last = decoded
        self.last_header = header or 0
        self.last_frame_at = now
        self.count += 1
        self.gap = True
        self.pdt005_preamble = False

    def feed(self, pulses: Sequence[int], now: float) -> list[tuple[Model, Command]]:
        if now - self.last_callback > _CALLBACK_GAP:
            if self.frame:
                _LOGGER.debug("RX discarded %d partial timings after callback gap", len(self.frame))
            self.reset()
        self.last_callback = now
        result: list[tuple[Model, Command]] = []
        if len(pulses) == 2 and _matches(pulses[0], 560) and _idle_space(pulses[1], Model.PDT005):
            # A receiver may deliver the OEM preamble by itself with its own idle suffix.
            self.frame.clear()
            self.preamble_mark = False
            self.pdt005_preamble = True
            return result
        decoded_full = False
        for index, pulse in enumerate(pulses):
            if self.preamble_mark and _matches(pulse, -20682):
                # The PDT005 leading pair identifies another OEM button press,
                # even when callback timestamps do not expose the idle interval.
                self.frame.clear()
                self.preamble_mark = False
                self.pdt005_preamble = True
                continue
            self.preamble_mark = _matches(pulse, 560) and len(self.frame) in (0, 66)
            if pulse >= 7000:
                if self.frame:
                    _LOGGER.debug("RX discarded %d partial timings at next header", len(self.frame))
                self.frame = [pulse]
            elif self.frame:
                self.frame.append(pulse)
                if len(self.frame) == 67:
                    decoded = _decode(self.frame)
                    first_header = self.frame[0]
                    self.frame.clear()
                    if decoded:
                        decoded_full = True
                        self._accept(decoded, now, result, header=first_header)
                    else:
                        _LOGGER.debug(
                            "RX rejected candidate header=%d stop=%d", first_header, pulse
                        )
            elif pulse < 0 and self.last:
                gap = PROFILES[self.last[0]].gap
                # Receivers such as ESPHome's RMT append the idle threshold at
                # callback end. A short final value cannot rule out an OEM gap.
                self.gap = _matches(pulse, -gap) or (index == len(pulses) - 1 and -pulse < gap)
        if not decoded_full and (decoded := _decode_delimited(pulses)) is not None:
            self.frame.clear()
            # The final idle is a boundary marker. Deduplicate by command, cadence
            # and OEM framing evidence rather than its reported duration.
            self._accept(decoded, now, result)
        return result
