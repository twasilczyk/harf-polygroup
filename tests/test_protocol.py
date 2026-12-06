"""Timing goldens and OEM boundaries from the characterization documents."""

import pytest

from custom_components.harf_polygroup.protocol import PROFILES, Command, Decoder, Model, encode

CASES = [
    (
        Model.PDT015,
        0x1012,
        433895000,
        4,
        91148,
        354461,
        181687,
        [0xFF, 0x66, 0xAA, 0x55, 0x99, 0xDD, 0x44, 0x88],
    ),
    (Model.PDT002, 0x0738, 433929360, 6, 126135, 735631, 260504, [0x0C, 0x0A, 0x0B]),
    (Model.PDT005, 0x55AA, 433980000, 5, 125449, 606563, 253886, [0x0C]),
]


@pytest.mark.parametrize("model,address,hz,repeats,period,duration,silence,codes", CASES)
def test_every_waveform(model, address, hz, repeats, period, duration, silence, codes):
    profile = PROFILES[model]
    assert profile.frequency == hz
    for cmd, code in zip(profile.commands, codes, strict=True):
        burst = encode(model, cmd)
        assert (burst.period, burst.duration, burst.silence) == (period, duration, silence)
        bits = f"{address:016b}{code:08b}{255 - code:08b}"
        frame = [profile.header, -profile.header_low]
        for bit in bits:
            frame.extend([profile.mark, -(profile.one if bit == "1" else profile.zero)])
        frame.append(profile.stop)
        assert list(burst.pulses) == (frame + [-profile.gap]) * (repeats - 1) + frame
        # Reconstruct the characterized original burst, independently of TX repeat count.
        oem = (frame + [-profile.gap]) * (profile.oem - 1) + frame
        if model == Model.PDT005:
            oem = [560, -20700, *oem[:-1]]
        elif model == Model.PDT002:
            oem[0] = 12400
        decoder = Decoder()
        presses = []
        for i in range(0, len(oem), 9):
            presses.extend(decoder.feed(oem[i : i + 9], i * 0.0001))
        assert presses == [(model, cmd)]
        if model in (Model.PDT002, Model.PDT005):
            assert Decoder().feed([*oem, *oem], 0) == presses * 2
        assert decoder.feed(frame, 1.5) == presses
        assert decoder.feed([-125000, *frame], 1.6) == presses


def test_reject_invalid_complement_unknown_code_and_address():
    p = PROFILES[Model.PDT015]
    for word in (0x10128876, 0x101201FE, 0x10138877):
        pulses = [p.header, -p.header_low]
        for b in f"{word:032b}":
            pulses.extend((p.mark, -(p.one if b == "1" else p.zero)))
        assert Decoder().feed([*pulses, p.stop], 0) == []
    burst = encode(Model.PDT015, Command.WHITE)
    assert Decoder().feed(burst.pulses[:60], 0) == []


@pytest.mark.parametrize("model", list(Model))
def test_receiver_idle_marker_does_not_turn_each_repeat_into_a_press(model):
    command = Command.TOGGLE if model == Model.PDT015 else Command.NEXT
    frame = list(encode(model, command).pulses[:67])
    decoder = Decoder()
    # ESPHome RMT appends configured idle at the callback boundary.
    assert decoder.feed([*frame, -10000], 1) == [(model, command)]
    assert decoder.feed([*frame, -10000], 1.12) == []
    assert decoder.feed([-250000, *frame], 1.24) == [(model, command)]


def test_captured_pdt002_jitter_and_consecutive_presses(captured_frames):
    decoder = Decoder()
    down = captured_frames[Model.PDT002]
    up = (*encode(Model.PDT002, Command.UP).pulses[2:67], -12000)
    start = 1.0
    offsets = (0, 0.12595, 0.25314, 0.37871, 0.50818, 0.63403)
    for first_at in (start, start + 0.78, start + 2):
        assert [press for offset in offsets for press in decoder.feed(down, first_at + offset)] == [
            (Model.PDT002, Command.DOWN)
        ]
    assert decoder.feed(up, start + 2.75) == [(Model.PDT002, Command.UP)]
    assert decoder.feed(down, start + 2.88) == [(Model.PDT002, Command.DOWN)]


def test_captured_pdt005_preamble_repeat_and_incomplete_tail(captured_frames):
    decoder = Decoder()
    complete = captured_frames[Model.PDT005]
    incomplete = captured_frames["pdt005_incomplete"]
    assert Decoder().feed(incomplete, 0) == []
    offsets = (0.12, 0.242, 0.370, 0.494, 0.621, 0.746)
    # The next preamble separates presses even inside the normal repeat cadence.
    for start in (0.0, 0.90):
        assert decoder.feed([555, -10000], start) == []
        assert [
            press for offset in offsets for press in decoder.feed(complete, start + offset)
        ] == [(Model.PDT005, Command.NEXT)]
        assert decoder.feed(incomplete, start + 0.87) == []


def test_captured_frame_compatible_with_streaming_is_counted_once(captured_frames):
    decoder = Decoder()
    frame = captured_frames[Model.PDT002]
    p = PROFILES[Model.PDT002]
    assert decoder.feed([p.header, -p.header_low], 1) == []
    assert decoder.feed(frame, 1.04) == [(Model.PDT002, Command.DOWN)]
    assert decoder.count == 1
    assert decoder.feed(frame, 1.17) == []


@pytest.mark.parametrize("corruption", ["mark", "address", "complement", "command", "stop", "idle"])
def test_reject_corrupted_delimited_frames(captured_frames, corruption):
    frame = list(captured_frames[Model.PDT002])
    if corruption == "command":
        # Complement remains valid for the unsupported 0xFF command.
        frame[33:64:2] = [-2014] * 8 + [-1006] * 8
    else:
        index, value = {
            "mark": (0, -1017),
            "address": (1, -2014),
            "complement": (63, -1006),
            "stop": (-2, 600),
            "idle": (-1, -2014),
        }[corruption]
        frame[index] = value
    assert Decoder().feed(frame, 1) == []
    pdt005 = list(captured_frames[Model.PDT005])
    pdt005[0] = -4300
    assert Decoder().feed(pdt005, 1) == []
