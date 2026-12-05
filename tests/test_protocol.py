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
