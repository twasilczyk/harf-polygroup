# Polygroup tree power characterization

Power timing depends on the physical tree and PSU, not solely on the RF protocol. All timings are in milliseconds; original supplies unless noted.

## Measurements and production profiles

| Parameter | Small | Medium | Large |
|---|---:|---:|---:|
| Reference PSU | TS-8W29V | TS-26WL29V | TS-48W29V |
| Rated power | 8 W | 26 W | 48 W |
| Receiver tested | PDT005 #1 | PDT002 | PDT015 |
| Cold startup threshold (10 s OFF) | 468–484 | ~550 | ~1420 |
| Short-cycle synchronization startup threshold | 1125–1168 | 875–918 | Not swept |
| **Production startup delay** | **1500** | **1200** | **1800** |
| Power-down threshold | ~200–250 | ~1150 | 4468–4476 |
| **Production power-down delay** | **400** | **1400** | **5400** |
| Minimum reset threshold | 218–234 | ~1250 | 6034–6054 |
| **Production minimum reset duration** | **400** | **1500** | **7300** |
| Additional mode persistence delay (measured/proposed) | 0 | 0 | 0 |
| Additional brightness persistence delay (measured/proposed) | N/A | 0 | 0 |

PDT005 #2 passed bidirectional RF isolation tests with #1; other profile timings are assumed to match #1, not independently characterized. Approximate thresholds are reported estimates, not precise brackets.

## Margin policy

Use the upper measured endpoint (or reported estimate), add the greater of 20% or 100 ms, and round upward to a multiple of 100 ms:

```python
proposed_ms = 100 * ceil((measured_ms + max(100, 0.20 * measured_ms)) / 100)
```

Startup uses the higher characterized threshold (cold or short-cycle synchronization). Large startup uses the cold threshold and was validated at the production reset duration without a separate short-cycle sweep. These margins are engineering defaults, not statistically established bounds. Persistence is exempt: zero means no extra wait after RF completion, not instantaneous nonvolatile storage.

## Production validation

All three protocols passed manual synchronization and automated synchronization with production RF repetitions (PDT005: 5; PDT002: 6; PDT015: 4), production spacing and the final startup/reset pairs.

| Receiver | Startup / reset | Result |
|---|---:|---|
| PDT005 | 600 / 400 | Failed from steady white |
| PDT005 | 2000 / 400 | Passed |
| PDT005 | 600 / 10000 | Passed |
| PDT005 | 1100 / 1100 | Passed |
| PDT005 | 1500 / 400 | Passed; selected |
| PDT002 | 1200 / 400 | Not reliably synchronizing |
| PDT002 | 1200 / 1500 | Passed reliably; selected |
| PDT015 | 1800 / 7300 | Passed; selected |

Short-cycle startup can require substantially longer than cold startup. Electrical or software cause not established. Invalid PDT002 trials on the wrong tree are excluded. Starting in steady white alone can give a false positive for cyclic synchronization (four NEXT commands without any reset reach fading mixed); starting in RF OFF alone can also mask failed commands if the initial power cycle restores fading mixed. Verify both progression and recovery from arbitrary starting states.

Cyclic synchronization: initial full power cycle, then four NEXT + full power-cycle iterations; converges to fading mixed. PDT015: initial full power cycle, then direct mode selection (steady color → steady white tested).

Shared-address PDT005 isolation: all four production tests passed, targeting each tree with one or three NEXT commands while the sibling was OFF. Both trees initially steady white; sibling mode preserved after restoration. Isolation delay and minimum OFF duration both 400 ms. Large/medium isolation delays are derived from characterization, not independently validated in a shared-address pair.

## Test definitions and limitations

- Power-up: delay from HA plug ON confirmation to RF mode-change transmission; pass if mode changes.
- Power-down: delay from OFF confirmation to transmission; pass if new mode persists after restoring AC. Failure alone does not prove RF reception ceased.
- Minimum reset: begin RF OFF with plug ON; cycle AC; pass if lights turn ON after restoration.
- Persistence: transmit mode/brightness change, wait test delay after transmission, remove and restore AC, verify setting.

Individual characterization used two RF repetitions and HA switch confirmations, not directly measured relay edges. Production diagnostics used encoded burst duration and a safety margin to estimate completion when native ESPHome RF completion was unavailable. Actual hardware scheduling latency remains unmeasured. Supply charge, load, and switch latency can affect results.

## PSU swap

PDT002 with borrowed TS-48W29V: power-down threshold 3515–3554, versus ~1150 with TS-26WL29V. The same 48 W PSU on PDT015 gives 4468–4476. Both PSU and tree/load affect timing. Other swapped-PSU timings were not tested.

## Final implementation

The integration also offers an **unvalidated 100 W (xlarge) profile** as a
conservative extrapolation. Allow 4000 ms after confirmed power-up, 12000 ms
for discharge, and 16000 ms of continuous OFF time for a full reset. Extra
persistence delay is 0 ms after estimated RF completion. No 100 W supply was
measured in these trials. Select the profile explicitly when using that supply.

Include a per-physical-tree `Power supply` selector (Small 8 W / Medium 26 W / Large 48 W) when a smart plug is configured. Default PDT005 → Small, PDT002 → Medium, PDT015 → Large. Keep profile constants separate from RF protocol definitions. PSU labels are selection aids, not guarantees of timing. Implement the selector together with final power orchestration; current diagnostics remain temporary.
