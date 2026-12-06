# Polygroup Trees build progress

## Production hardening and v0.1.0 readiness

1. Separate partial frame expiry from repeat-train recognition and correlate shared observations across receivers.
2. Reconcile failed sibling restoration and keep eligible brightness controls visible during temporary isolation.
3. Audit interruption, persisted timing evidence, missing hardware bindings and HA entity conventions.
4. Verify the supported HA baseline, local tests and validators, then document release steps and remaining RF ambiguity.

Complete. RX replay covers dropped, corrupt, delayed and batched callbacks, asymmetric reception, and decoder reset during a press. Sibling isolation preserves applicable dimming controls, and failed restoration reconciles supply and intent independently. Deleted hardware UUIDs are reported in Repairs. The persistence audit confirmed the existing safe-off evidence and relay-delay configuration checks.

HA 2026.12.0 passed 417 tests, including 53 additional cases. Ruff lint and formatting, basedpyright, translation parity and whitespace checks passed. Hassfest reported zero invalid integrations and two existing brand image size warnings. The reference HACS run failed only on missing GitHub topics. The manifest now declares the Lighting category. Add the GitHub topics manually and rerun the hosted check before publishing v0.1.0.

## Power and effect control reporting

1. Trace HA control requests, RF accounting, brightness preemption and restore boundaries.
2. Add transient per-tree power and effect intent and reconcile it at operation boundaries.
3. Exercise published HA states during queued controls, failures, overrides, isolation and unload, then run the full checks.

Complete. Accepted power and effect targets are published separately from RF estimates and saved state. Requests retain RF execution order, and rapid toggles use the latest accepted power. Tests cover all active modes of the two cyclic models, direct commands, delayed plug confirmation, failures, external overrides, brightness preemption, isolation and reload.

On HA 2026.12.0, all 364 tests passed with 134 dependency warnings. Ruff lint and formatting, basedpyright and the Git whitespace check passed. Tests use native HA entities with mocked radios and switches.

## Configuration and fresh initialization

1. Finish reconfiguration on one form and validate its candidate before writing.
2. Expose the existing relay delay as a live configuration number, with changes serialized against RF and isolation.
3. Keep fresh trees unsynchronized through the initial plug observation, then test restoration and passive setup.

Complete. Reconfiguration saves all validated selections on one screen. The relay delay is a live configuration number for plugged trees and retains its config entry key. Delay updates wait for group operations to finish, and replacing the plug resets its delay. Fresh state remains unknown for all initial supply combinations, with or without RF learning.

On HA 2026.12.0, 333 tests passed with 103 dependency warnings. Ruff lint and formatting, basedpyright and the Git whitespace check passed. Hassfest reported zero invalid integrations and two existing brand image size warnings. Validation used Home Assistant's form schema, mocked radios and switches, and the real config entry serialization path.

## Final hardware validation

1. Separate power/mode synchronization from brightness recovery on the existing sensor.
2. Verify the staged relay-delay field through HA form serialization and exercise cumulative and restored timing.
3. Replay the captured header-loss formats through decoding, learning and operational RX.

Complete. The prior relay delay implementation was already staged locally. HA's frontend schema serializer exposes its numeric box during setup and reconfiguration, and tests cover persistence, removal, relay deadlines and restoration evidence. The captured PDT002 DOWN and PDT005 NEXT each apply once per press in native HA RX replay. PDT005's incomplete tail is rejected, and the full-header waveform tests and learning timeout coverage pass. Identical presses may be uncertain when callback loss removes both timing and framing evidence.

On HA 2026.12.0, 323 tests passed. Ruff lint and formatting and basedpyright passed. Hassfest reported zero invalid integrations and two existing brand image size warnings. The supplied hardware captures were replayed through the native mock receiver.

## Hardware validation follow-up

1. Correct minimum brightness presentation and derive synchronization status from active receiver knowledge.
2. Add and verify per-plug relay delay across power, isolation and restoration.
3. Exercise native RF learning and HA flow notifications, improve RX diagnostics and test shared-address configuration.

Complete in software. HA 2026.12.0 passed 304 tests covering brightness mapping and recovery status, optimistic relay timing and isolation, automatic flow refresh notifications, retry and cancellation cleanup, and passive shared-address setup. Ruff lint and formatting and basedpyright passed. Hassfest reported zero invalid integrations and two existing brand image size warnings.

The tested native RX path handles all three reconstructed protocols, and deduplication now handles short trailing receiver idle markers. Native timing arrays from the failing PDT002 and PDT005 hardware are still needed to determine whether essential header or payload information reaches HA. The README includes the exact logger and capture steps. Manual second-tree setup did not change the first PDT005 in tests. A genuine shared-address remote command during learning can update the first tree.

## Brightness responsiveness

1. Use exact deltas for known levels and preserve reported estimates at the endpoints.
2. Publish pending targets and run brightness in an owned background operation.
3. Coalesce slider changes and prioritize competing controls at safe RF boundaries.

Stage 1 passed 224 focused tests, including all 13×13 known and unknown brightness plans.

Stage 2 passed a native HA service test with RF submission blocked. The service returned, the slider showed level 10, and the diagnostic and saved state still showed level 3.

Stage 3 is complete. Barrier tests cover same-tree retargeting during cooldown, native submission and the completion guard, shared-address handoff, FIFO transmitter access, synchronization priority, external overrides, stale queued work, unload and config-flow reconfiguration. A combined request finishes its power and effect operation before starting the brightness worker. A shared-address tree may use a separate isolation window for each of those two operations.

The final HA 2026.12.0 suite passed all 287 tests with mocked RF and smart plugs. The 69 warnings came from HA's HTTP server and the backoff dependency. Ruff lint and formatting, basedpyright and the Git whitespace check passed.

## Native brightness and desynchronization recovery

1. Retire enforcement entities and clean old settings without changing remaining IDs.
2. Build explicit brightness planning and recovery on the existing RF operation and verify HA service and dashboard behavior.
3. Test migration, interruption, power cycles and restart, then run the full checks.

Complete. On HA 2026.12.0, all 273 tests passed with simulated hardware and controlled time. Ruff lint and formatting and basedpyright passed. Hassfest reported zero invalid integrations and two existing brand image size warnings. Upgrade tests cover legacy per-mode switches, the later shared switch, both configuration numbers, persisted setting removal and stable light and diagnostic IDs. The pinned HA frontend reads the published capability for slider visibility and keeps an unknown brightness value interactive.

## Shared enforcement and light dimming

1. Consolidate the two switches, migrate their saved flags and preserve both brightness targets.
2. Report effect-specific light color modes and route native dimming through the existing interruptible RF operation.
3. Verify migration, service behavior and status wording, then run the full checks.

Complete. HA 2026.12.0 passed all 261 tests with simulated hardware. Tests cover every legacy switch combination, passive migration and reload, effect-dependent dashboard capabilities, combined effect/brightness calls, all 13 brightness levels, and fixed-brightness PDT005. Ruff lint and format checks and basedpyright passed. Hassfest reported zero invalid integrations and two size warnings for existing branding images. The README explains the Estimated status and the replacement switch.

## Hardware feedback follow-up

1. Apply enabled brightness settings on the active steady mode and let new power requests interrupt brightness at safe RF boundaries.
2. Show a toggle for known power and allow ordinary plug cycles to resume immediately when both possible receiver outcomes agree. Keep synchronization, isolation and RF transmission deadlines intact.
3. Exercise the HA entity services and controlled-time interruption paths, update usage notes, then rerun the suite, Ruff and basedpyright.

All three follow-up steps are complete. In HA 2026.12.0 the full suite passed 254 tests. A concurrent HA light toggle stopped a turn-on brightness sequence after its first submitted adjustment. Other regressions cover slider edits, retargeting during a burst, preemption while waiting for a transmitter, toggle presentation and rapid large-supply cycles. When the receiver needs a full reset, it still gets 7.3 seconds total from confirmed OFF. Ruff lint and formatting, basedpyright and tagged HA hassfest passed. These checks used simulated radios and switches.

The specification is in `docs/build-prompt.md`. Each stage ends with focused checks. Resume at the first open stage, inspect the working tree, and rerun its checks before building on it. Work stays local.

| Stage | Deliverable and acceptance check | Status |
| --- | --- | --- |
| 1 | Pure RF codec, streaming OEM decoder, receiver transitions, brightness plans and PSU profiles. Check exact measured timings, malformed input and reset convergence. | Complete. 204 tests passed in HA 2026.12.0. |
| 2 | Native RF discovery, UUID resolution, subscription lifecycle, transmission deadlines and confirmed switch transitions. Check against the installed HA 2026.12.0 APIs. | Complete. Exercised native submissions, provider replacement, disconnect, reconnection, rename, cleanup and confirmed switch operations. |
| 3 | Shared identity isolation, per-tree operations, synchronization, overrides, failure cleanup and passive persistence. Exercise concurrency and interruption with controlled time. | Complete. Exercised both isolation directions, canonical synchronization, concurrent requests, cancellation during RF, remote interruption, external OFF during isolation, and a relay changing state before its provider raised an error. |
| 4 | Configuration, learning and reconfiguration, conflict validation, entry lifecycle and model-dependent translated entities. Check setup, reload, renames and stable IDs. | Complete. 18 HA lifecycle/flow cases passed. Verified device-only light name, conditional entities, passive settings, reload/removal, UUID rename and timeout fallback. |
| 5 | Marketplace packaging, branding, README, CI and final verification. Run the full suite, Ruff formatting and lint, and basedpyright. Review power isolation, timing and unload paths. | Complete. Added Marketplace metadata, original branding, installation and usage documentation, MIT license, and GitHub Actions jobs for HA and HACS validation plus Python checks. |

## Original build verification

- HA 2026.12.0 and Python 3.14.4. The full pytest suite passed all 246 cases. The 35 warnings originated in Home Assistant's HTTP server and the backoff dependency.
- Ruff lint and format checks passed. Basedpyright reported zero errors and zero warnings.
- The official HA Core 2026.12.0 hassfest validated one integration and reported zero invalid integrations, including checks for branding, translations, icons, manifest and config flow. English translations match the source strings. Git whitespace checks passed.
- Validation used the sibling project's existing Python environment. Hassfest and its validation-only dependencies were run from a temporary directory. Hosted GitHub Actions and physical RF hardware were outside this local run.

## Operational decisions

RF submissions use conservative return-time deadlines because the native provider cannot confirm receiver execution. Shared-address RF operations require every configured sibling to be loaded with a known plug state. During a same-session reload, inferred memory is retained only with evidence that the same discharged supply stayed continuously off. Across an HA restart RF estimates start unknown. The 100 W profile remains an unvalidated extrapolation. The user-facing details are in `README.md`.

## Starting point

The project began with the build prompt and the two characterization documents. The sibling `../harf-rhine` checkout is at the specified commit `87b3e138e4d1e7f2748bc076d98718c210f51971` and contains a test environment. Preserve both characterization documents and document the extrapolated 100 W profile. No hardware validation is implied by software checks.
