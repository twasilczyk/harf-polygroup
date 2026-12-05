# Polygroup Trees — RF protocol characterization

Scope: PDT015, PDT002 and PDT005 Christmas tree receivers, tested using OpenHARF's 433 MHz CC1101 radio. IQ recordings: USRP B200/Gqrx, 2 MSps (0.5 µs sample spacing). This document consolidates the recorded experimental results and selected production constants; it does not represent a new analysis of the IQ files. Power timing is documented separately in `power-characterization.md`.

## Encoding and commands

OOK pulse-distance encoding, MSB first, 32-bit payload: `[address high, address low, command, command XOR 0xFF]`. Each complete frame consists of header HIGH/LOW, 32 data HIGH/bit LOW pairs, and stop HIGH. Insert the normal LOW gap between repeated frames.

| Receiver | FCC ID | Observed address | Commands (hex) |
|---|---|---|---|
| PDT015 | 2A62O-PDT015TS | `1012` | Power toggle `FF`; steady white `66`; fading white `AA`; steady color `55`; fading color `99`; fading mixed `DD`; brightness down `44`; brightness up `88` |
| PDT002 | 2APJZ-CW002 | `0738` | Next mode `0C`; brightness down `0A`; brightness up `0B` |
| PDT005 | 2APJZ-CW005 | `55AA` | Next mode `0C` |

Addresses are observed identities, not necessarily model-wide constants; both tested PDT005 trees share `55AA`. Original commands work; no additional useful undocumented commands were found.

PDT002/005 cycle: steady white → fading white → steady color → fading color → fading mixed → RF OFF → steady white. PDT015 uses direct mode selection and a separate power toggle. PDT002/015 support 13 brightness levels with independent white/color brightness memory; adjustments saturate and apply to steady modes only. PDT005 has no brightness control.

### OEM frame boundaries

- PDT015: five complete frames.
- PDT002: six frames; first header HIGH shortened (~12.4 ms rather than ~15.2 ms).
- PDT005: leading HIGH ~560 µs and LOW ~20.7 ms; seven headers, six complete frames; final stop HIGH absent.
- Production normalizes every frame to a full header, payload and stop HIGH, removing the special leading/trailing cases. This structure was verified in `openharf3` and on receivers.

## Carrier frequency

Measurements in MHz. PDT002 and PDT005 each used the same remote powered at 2.4/3.2 V; PDT015 used two separate remotes at the stated battery voltages.

| Model | Low voltage | Measured low | High voltage | Measured high | FCC-listed | Production target | OpenHARF measured |
|---|---:|---:|---:|---:|---:|---:|---:|
| PDT015 | 2.92 V | 433.891287 | 3.08 V | 433.885945 | 433.895 | **433.895000** | 433.895285 |
| PDT002 | 2.4 V | 433.931953 | 3.2 V | 433.929360 | 434.000 | **433.929360** | 433.929797 |
| PDT005 | 2.4 V | 433.976037 | 3.2 V | 433.978007 | 433.980 | **433.980000** | 433.980566 |

Production uses the FCC-listed frequency for PDT015/005 and the measured high-voltage frequency for PDT002. `openharf3` carrier errors relative to these targets were +285, +437 and +566 Hz respectively. Absolute SDR calibration uncertainty is not quantified.

Low-voltage relative to high-voltage measurements:

| Model | Regular pulse timing difference | Relative RF power |
|---|---:|---:|
| PDT015 | ~0.15% | −3.25 dB |
| PDT002 | ~0.76% longer | −2.82 dB |
| PDT005 | ~1.30% longer | −4.1 dB |

PDT015 is an inter-unit comparison, not a controlled voltage experiment. RF power differences are relative capture measurements, contingent on comparable gain and placement. No change in OEM repetition counts was reported for these recordings.

FCC references: [PDT015](https://fccid.io/2A62O-PDT015TS), [PDT002](https://fccid.io/2APJZ-CW002), [PDT005](https://fccid.io/2APJZ-CW005). OEM certification does not establish OpenHARF regulatory compliance.

## Pulse timing

All durations in µs. These are the selected high-voltage OEM timing measurements rounded to integer microseconds, used as fixed production targets; raw per-pulse distributions are not reproduced here.

| Pulse | PDT015 | PDT002 | PDT005 |
|---|---:|---:|---:|
| Header HIGH | 9898 | 15129 | 14777 |
| Header LOW | 5926 | 10094 | 9851 |
| Data HIGH | 1011 | 1013 | 987 |
| Bit 0 LOW | 575 | 1006 | 993 |
| Bit 1 LOW | 1796 | 2014 | 1980 |
| Stop HIGH | 1010 | 1013 | 987 |
| Inter-frame LOW | 10131 | 21179 | 20682 |

`openharf3`: all 15 frames decoded (five manually selected repetitions per model); reported median pulse-width errors within ~1 µs of targets. A shared data/stop HIGH constant is acceptable for PDT015 (1 µs difference). Normalized waveform durations depend on payload bit population.

## Repetition and cooldown measurements

A long burst can cause multiple executions. Single complete frames worked for PDT015/002; PDT005 was intermittently unreliable with one but reliable with two.

| Parameter | PDT015 | PDT002 | PDT005 |
|---|---:|---:|---:|
| OEM repetitions | 5 | 6 | 7 |
| Complete OEM frames | 5 | 6 (short first header) | 6 |
| Maximum consistently single-executing repeats | 5 | 7 | 6 |
| First unsafe count | 6 | 8 | 7 (mixed) |
| Consistently double-executing count | 6 | 8 | 8 |
| **Production repetitions** | **4** | **6** | **5** |
| Estimated minimum start-to-start interval (ms) | 445 | 870 | 735 |

### Repeated-command spacing trials

Three consecutive identical logical commands, using the specified number of frames per command and silence after each burst. Pass means all three commands execute once each. Mixed means intermittent success. Values are requested silence in ms, not start-to-start intervals.

| Model | Repetitions | Failed silence | Mixed | Passed silence |
|---|---:|---|---|---|
| PDT015 | 1 | 360, 363, 364 | — | 365, 414 |
| PDT015 | 2 | 270, 272 | 273 | 275 |
| PDT015 | 3 | — | — | 181, 182 |
| PDT015 | 4 or 5 | — | — | 0 (historical test) |
| PDT002 | 1 | 765 | — | 766, 816 |
| PDT005 | 2 | 500 | — | 505, 555 (both trees at 555) |
| PDT005 | 3 | — | 375 | 380 |
| PDT005 | 4 | — | — | 250, 255 |

For the reference test payloads below, the closest measured fail/pass start-to-start intervals were 445.017/446.017 ms (PDT015, one repeat), 869.956/870.956 ms (PDT002, one repeat) and 730.216/735.216 ms (PDT005, two repeats). Selected minimum interval constants are engineering estimates, not exact receiver timer measurements. A later frame may be accepted when an earlier frame is missed; receiver firmware behavior is inferred, not directly observed. Zero-silence tests can merge the stop HIGH and following header HIGH and are not a production recommendation.

## Production policy

Keep RF parameters fixed in source, separate from configurable power-supply profiles. Use one repetition of headroom below the maximum safe count and one full frame period of cooldown headroom:

```python
REPETITION_MARGIN = 1
COOLDOWN_MARGIN_FRAMES = 1
repetitions = min(OEM_REPETITIONS, MAX_SAFE_REPETITIONS - REPETITION_MARGIN)
frame_period_us = frame_duration_us + interframe_gap_us
burst_duration_us = repetitions * frame_duration_us + (repetitions - 1) * interframe_gap_us
command_interval_us = MIN_COMMAND_INTERVAL_US + COOLDOWN_MARGIN_FRAMES * frame_period_us
silence_us = command_interval_us - burst_duration_us
```

Derive durations from actual encoded pulses (sum of absolute durations, excluding trailing gap). Use the preceding command's duration for its start-to-start spacing, including across separate API submissions. Replace rather than add to any trailing gap. Reject unexpected negative silence. Apply the same cooldown policy to different commands conservatively; the threshold experiments primarily used identical commands. Batch commands where appropriate and serialize conflicting transmissions.

### Calculated reference timings (µs)

| Parameter | PDT015 UP `10128877` | PDT002 UP `07380BF4` | PDT005 NEXT `55AA0CF3` |
|---|---:|---:|---:|
| One complete frame | 81017 | 104956 | 104767 |
| Frame period | 91148 | 126135 | 125449 |
| Production burst | 354461 | 735631 | 606563 |
| Production command interval | 536148 | 996135 | 860449 |
| Inter-command silence | 181687 | 260504 | 253886 |
| Two-frame diagnostic burst | 172165 | 231091 | 230216 |

These calculations use the exact timing constants in this document, including the separate PDT015 stop HIGH duration. They are illustrative, not universal fixed burst durations.

## Validation status and limitations

- Final 4/6/5-frame production policy was exercised successfully by automated synchronization on PDT015/002/005 using their final power profiles. PDT005 also passed single- and three-command RF isolation tests in both directions. This is functional validation, not exhaustive testing of all command sequences or environmental conditions.
- Earlier individual power characterization used two frames to reduce uncertainty. Subsequent production diagnostics used the final repetition/cooldown policy.
- The HA ESPHome adapter cannot directly acknowledge RF completion. Diagnostics use a conservative estimated deadline based on transmission submission, actual encoded burst duration and a frame-period allowance, accounting for existing adapter waits. Unusually delayed native execution remains a limitation.
- Long brightness sequences and different-command cooldown boundaries were not exhaustively revalidated; investigate if production behavior warrants it.

## Recording inventory

Basenames below correspond to paired `.sigmf-data` and `.sigmf-meta` files.

| Recording(s) | Purpose |
|---|---|
| `PDT-015-08`, `PDT-002-29V(1)`, `PDT-005-3V(1)` | Original OEM remote captures |
| `pdt002-2.4v`, `pdt002-3.2v` | Same-remote voltage comparison |
| `pdt005-2.4v`, `pdt005-3.2v` | Same-remote voltage comparison |
| `pdt015-2.92v`, `pdt015-3.08v` | Two separate remotes |
| `openharf`, `openharf2`, `openharf3` | Iterative waveform verification; `openharf3` final normalized timing |
| `gqrx_20261203_070105_433776000_2000000_fc` | PDT002 triple UP, one repeat, 250 ms silence |
| `gqrx_20261203_070116_433776000_2000000_fc` | Same, 10 ms silence |
| `gqrx_20261203_070124_433776000_2000000_fc` | Same, zero silence; merged HIGH boundaries |

Measurement method: native complex IQ magnitude with locally normalized edge thresholds and short smoothing/persistence checks; decode payloads and verify command complement; estimate carrier from phase increments within stable HIGH intervals. The 0.5 µs sample interval is not a guarantee of absolute edge accuracy. Values are consolidated from the prior characterization and engineering handoff, not newly extracted from these recordings.
