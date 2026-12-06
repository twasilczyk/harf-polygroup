"""Timing goldens and OEM boundaries from the characterization documents."""

import pytest

from custom_components.harf_polygroup.protocol import (
    PROFILES,
    Command,
    Decoder,
    Model,
    Press,
    encode,
    repeat_period,
    repeat_slots,
)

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


def commands(presses):
    return [(press.model, press.command) for press in presses]


@pytest.mark.parametrize("model,address,hz,repeats,period,duration,silence,codes", CASES)
def test_every_waveform(model, address, hz, repeats, period, duration, silence, codes):
    profile = PROFILES[model]
    assert profile.frequency == hz
    for cmd, code in zip(profile.commands, codes, strict=True):
        burst = encode(model, cmd)
        assert (burst.period, burst.duration, burst.silence) == (period, duration, silence)
        assert repeat_period(model) == period / 1e6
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
        assert commands(presses) == [(model, cmd)]
        if model in (Model.PDT002, Model.PDT005):
            assert commands(Decoder().feed([*oem, *oem], 0)) == commands(presses) * 2
        assert commands(decoder.feed(frame, 1.5)) == commands(presses)
        assert commands(decoder.feed([-125000, *frame], 1.6)) == commands(presses)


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
    assert decoder.feed([*frame, -10000], 1) == [Press(model, command, 1)]
    assert decoder.feed([*frame, -10000], 1.12) == []
    assert decoder.feed([-250000, *frame], 1.24) == [Press(model, command, 1.24, True)]


def test_captured_pdt002_jitter_and_consecutive_presses(captured_frames):
    decoder = Decoder()
    down = captured_frames[Model.PDT002]
    up = (*encode(Model.PDT002, Command.UP).pulses[2:67], -12000)
    start = 1.0
    offsets = (0, 0.12595, 0.25314, 0.37871, 0.50818, 0.63403)
    for first_at in (start, start + 0.78, start + 2):
        assert commands(
            press for offset in offsets for press in decoder.feed(down, first_at + offset)
        ) == [(Model.PDT002, Command.DOWN)]
    assert commands(decoder.feed(up, start + 2.75)) == [(Model.PDT002, Command.UP)]
    assert commands(decoder.feed(down, start + 2.88)) == [(Model.PDT002, Command.DOWN)]


def test_captured_pdt005_preamble_repeat_and_incomplete_tail(captured_frames):
    decoder = Decoder()
    complete = captured_frames[Model.PDT005]
    incomplete = captured_frames["pdt005_incomplete"]
    assert Decoder().feed(incomplete, 0) == []
    offsets = (0.12, 0.242, 0.370, 0.494, 0.621, 0.746)
    # The next preamble separates presses even inside the normal repeat cadence.
    for start in (0.0, 0.90):
        assert decoder.feed([555, -10000], start) == []
        assert commands(
            press for offset in offsets for press in decoder.feed(complete, start + offset)
        ) == [(Model.PDT005, Command.NEXT)]
        assert decoder.feed(incomplete, start + 0.87) == []


def test_captured_frame_compatible_with_streaming_is_counted_once(captured_frames):
    decoder = Decoder()
    frame = captured_frames[Model.PDT002]
    p = PROFILES[Model.PDT002]
    assert decoder.feed([p.header, -p.header_low], 1) == []
    assert commands(decoder.feed(frame, 1.04)) == [(Model.PDT002, Command.DOWN)]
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


@pytest.mark.parametrize("model", list(Model))
@pytest.mark.parametrize("loss", [(1,), (1, 2), (0, -1), (0, 1, -1), "corrupt"])
def test_missing_repeat_slots_do_not_restart_the_train(model, loss, captured_frames):
    command = {Model.PDT015: Command.TOGGLE, Model.PDT002: Command.DOWN}.get(model, Command.NEXT)
    frame = captured_frames.get(model) or (*encode(model, command).pulses[:67], -10000)
    period, slots = repeat_period(model), repeat_slots(model)
    decoder = Decoder()
    first_at = 10.0
    jitter = (0.002, -0.003, 0.014, -0.006, 0.008, 0.005)
    observed = []
    for slot in range(slots):
        if loss != "corrupt" and (slot in loss or slot - slots in loss):
            continue
        pulses = frame
        if loss == "corrupt" and slot == 1:
            pulses = (*frame[:-2], 20, frame[-1])
        observed.extend(decoder.feed(pulses, first_at + slot * period + jitter[slot]))
    assert commands(observed) == [(model, command)]
    # Even a late first observation cannot extend this train to the new press.
    assert commands(decoder.feed(frame, first_at + (slots + 2) * period)) == [(model, command)]


@pytest.mark.parametrize("model", [Model.PDT002, Model.PDT005])
def test_explicit_start_separates_identical_presses_with_an_incomplete_train(
    model, captured_frames
):
    decoder = Decoder()
    if model == Model.PDT002:
        frame = (12400, *encode(model, Command.NEXT).pulses[1:67], -10000)
        assert decoder.feed(frame, 1.0) == [Press(model, Command.NEXT, 1.0, True)]
    else:
        frame = captured_frames[model]
        decoder.feed([555, -10000], 0.87)
        assert decoder.feed(frame, 1.0)[0].marked
        decoder.feed([555, -10000], 1.12)
    (press,) = decoder.feed(frame, 1.25)
    assert (press.model, press.command, press.marked) == (model, Command.NEXT, True)
    assert press.first_at == pytest.approx(
        1.25 if model == Model.PDT002 else 1.12 + repeat_period(model)
    )


def test_partial_frame_expires_without_forgetting_the_valid_train(captured_frames):
    decoder = Decoder()
    model = Model.PDT002
    frame = captured_frames[model]
    assert decoder.feed(frame, 1)
    assert decoder.feed(encode(model, Command.DOWN).pulses[:10], 1.01) == []
    assert decoder.feed(frame, 1 + 2 * repeat_period(model)) == []
    assert not decoder.frame


@pytest.mark.parametrize("model", list(Model))
def test_delayed_callback_and_successor_can_share_a_repeat_slot(model, captured_frames):
    decoder = Decoder()
    command = {Model.PDT015: Command.TOGGLE, Model.PDT002: Command.DOWN}.get(model, Command.NEXT)
    frame = captured_frames.get(model) or (*encode(model, command).pulses[:67], -10000)
    period = repeat_period(model)
    arrivals = (0, 2 * period - 0.004, 2 * period + 0.006, 3 * period, 4 * period, 5 * period)
    assert commands(
        press for at in arrivals[: repeat_slots(model)] for press in decoder.feed(frame, 2 + at)
    ) == [(model, command)]
