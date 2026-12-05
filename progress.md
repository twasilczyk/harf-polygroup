# Polygroup Trees build progress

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
