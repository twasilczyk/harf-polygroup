# Implement Polygroup Trees Home Assistant integration

This is the original implementation brief. See the [README](../README.md) for current installation and behavior.

Build a production-quality HA custom integration from scratch in the current workspace. Do not extend the experimental characterization implementation.

## 1. Project identity and references

- Repository: `twasilczyk/harf-polygroup`
- Domain: `harf_polygroup`
- Display name: `Polygroup Trees`
- Manufacturer: `Polygroup`
- Default device name: `Christmas tree`
- Integration type: `device`
- IoT class: `assumed_state`
- Version: `0.1.0`
- License: MIT
- Minimum HA version: 2026.12.0
- Distribution: HA Marketplace
- Dependency: `radio_frequency`
- External Python requirements: none

Read these characterization documents before implementing:
- `docs/protocol-characterization.md`
- `docs/power-characterization.md`

They contain measured RF and power parameters, production constants, receiver behavior, and experimental limitations. Preserve them.

Primary architectural reference:
https://github.com/twasilczyk/harf-rhine/tree/87b3e138e4d1e7f2748bc076d98718c210f51971

Especially inspect its native RF RX/TX implementation, config flow, registry UUID handling, receiver lifecycle tracking, persistence, entity conventions, Marketplace README and tests.

Secondary references, only when needed:
- https://github.com/twasilczyk/harf-dooya — command serialization, cancellation and orchestration.
- https://github.com/twasilczyk/harf-insoma — passive configuration entities.

These are working but largely AI-generated integrations, not authoritative templates. Verify HA API usage against HA 2026.12.0. Do not blindly copy implementations.

## 2. Architecture

Keep the integration self-contained. Separate responsibilities cleanly:

- Pure Python RF protocol encoding/decoding and receiver state transitions.
- PSU profiles and timing constants.
- Native HA RF transport and receiver lifecycle.
- Per-physical-tree controller and state.
- Shared RF identity group orchestration.
- Smart plug control and power-cycle tracking.
- Config/reconfigure flows.
- Thin HA entity platforms.

Use typed dataclasses, enums, explicit state transitions and `ConfigEntry.runtime_data` where appropriate. Avoid unnecessary abstraction layers, generic HARF frameworks and external dependencies.

One config entry represents one physical tree. Device identifiers and entity unique IDs derive from entry ID, never RF identity or hardware bindings.

## 3. RF protocol

Implement all three characterized models:

| Model | Address | Frequency Hz | Production repeats |
|---|---|---:|---:|
| PDT-015-08 | 1012 | 433895000 | 4 |
| PDT-002-29V | 0738 | 433929360 | 6 |
| PDT-005-3V | 55AA | 433980000 | 5 |

Initial scope is these characterized model/address combinations. Do not claim compatibility with untested addresses or models.

Use the exact pulse timing and command constants from the RF characterization document.

Encode normalized complete OOK frames, MSB first, with payload consisting of two address bytes, command and command complement.

Calculate repetition counts using:

`min(oem_repetitions, max_safe_repetitions - REPETITION_MARGIN)`

where `REPETITION_MARGIN = 1`.

Command start-to-start interval is the characterized receiver cooldown plus one complete frame period (`COOLDOWN_MARGIN_FRAMES = 1`).

Derive actual burst duration, frame period and trailing silence from encoded pulses. Enforce spacing across different commands and separate API submissions. Reject invalid timing calculations.

Encode explicit repeated frames and gaps; use native RF `repeat_count=0` for the complete encoded burst. Avoid accidental double repetition.

Implement a streaming RX decoder supporting fragmented timing callbacks, OEM waveform boundary peculiarities, reasonable timing tolerances, payload complement validation, model/address identification and supported-command validation.

Deduplicate repeated frames into logical remote commands. Do not deduplicate distinct consecutive button presses indiscriminately.

No experimental timing overrides, raw-command buttons or characterization entities.

## 4. Native HA RF API

Exclusively use HA 2026.12 native RF APIs:

- `async_get_transmitters`
- `async_get_receivers`
- `async_send_command`
- `async_subscribe_receiver`
- `RadioFrequencyReceivedSignal`

Follow the referenced Rhine commit.

No direct `aioesphomeapi` access, ESPHome-specific receiver fallback, HackRF dispatcher, legacy receiver identifiers or backwards compatibility shims.

Store hardware references as entity registry UUIDs. Handle entity renames, provider reloads, receiver disconnects and reconnections, and subscription cleanup.

Receiver discovery should consider OOK receivers with advertised frequency ranges overlapping the supported frequencies, with Rhine's ±500 kHz RX tolerance. This is a discovery heuristic, not guaranteed receiver bandwidth. Do not retune receivers.

TX must support the exact selected production frequency.

Treat accepted RF submissions as estimates, not acknowledgments. If native RF completion cannot be observed, use a conservative estimated completion deadline based on submission return, actual encoded airtime and one frame-period margin. Account for existing API waits where observable; avoid unnecessary duplicate waiting.

Preserve both physical completion and receiver cooldown deadlines.

Keep commands individually interruptible at logical-command boundaries rather than submitting an entire long, uninterruptible sequence.

Implement echo suppression at RF group level, including in-flight and delayed echoes. Document unavoidable ambiguity when an OEM command is identical to an overlapping local transmission.

## 5. Configuration flow

Follow Rhine's native HA config flow conventions, including `probatio`.

### Choose radios

One initial step, two native `EntitySelector` fields:
- Required `transmitter`: RF transmitter.
- Optional `receiver`: RF receiver.

Use domain `radio_frequency` and compatible entity filtering. Suggest a suitable receiver, allowing the user to clear it.

### Identify remote

If receiver selected, learn the model from a valid original remote transmission. Use the standard HA progress flow, with a 30-second timeout. On failure, offer retry or manual model selection.

Without a receiver, go directly to model selection.

Validate transmitter compatibility after the model is known.

### Power configuration

Optional `smart_plug`: native entity selector restricted to `switch` entities.

If configured, show a `power_supply` dropdown:
- `small`: 8 W (TS-8W29V)
- `medium`: 26 W (TS-26WL29V)
- `large`: 48 W (TS-48W29V)
- `xlarge`: 100 W

Default PDT005 to small, PDT002 to medium, PDT015 to large. Permit overrides.

Hide/omit PSU selection when no plug is configured.

### Conflict validation

Group by RF protocol identity (model/address), independently of selected transmitter or receiver.

Multiple physical trees sharing one RF identity require distinct smart plugs for every tree.

Reject:
- Duplicate RF identity with both trees lacking plugs.
- Duplicate RF identity with mixed plug/no-plug configuration.
- Reuse of the same smart plug, including across different RF identities.

Validate automatically during configuration, reconfiguration and runtime setup. Provide actionable translated error messages. Include disabled/unloaded configured entries in conflict checks.

Use stable physical tree identity independent of RF identity.

### Reconfiguration

Allow changing transmitter, receiver, plug and PSU profile without recreating entities or changing unique IDs.

Apply the same conflict checks, excluding the entry being reconfigured. Do not silently resolve conflicts by modifying other entries.

## 6. Power profiles

All values in milliseconds:

| Profile | Startup | Power-down | Minimum reset | Extra persistence |
|---|---:|---:|---:|---:|
| small | 1500 | 400 | 400 | 0 |
| medium | 1200 | 1400 | 1500 | 0 |
| large | 1800 | 5400 | 7300 | 0 |
| xlarge | 4000 | 12000 | 16000 | 0 |

The first three profiles are experimentally characterized. Xlarge is an unvalidated conservative extrapolation; document this explicitly.

Keep power profiles independent of RF profiles.

Measure waits from confirmed HA switch state transitions, not service-call initiation. Use monotonic deadlines. Confirm switch changes with bounded timeouts; unavailable/unknown is not OFF.

Track elapsed OFF time to avoid unnecessary waiting while still respecting reset and isolation requirements. Handle rapid OFF→ON transitions.

Zero additional persistence delay means zero extra wait AFTER RF completion, not immediate permission to remove power after submission.

## 7. Receiver behavior

Five active modes, in this order:
- Steady white
- Fading white
- Steady color
- Fading color
- Fading mixed

PDT002/PDT005 cycle through these five modes, then RF OFF, then steady white.

PDT015 has separate power toggle and direct mode commands. Direct mode commands are ignored while RF OFF.

PDT015/PDT002 support 13 saturating brightness levels, independently remembered for steady white and steady color. Fading modes ignore brightness changes. PDT005 has no brightness control.

After a complete AC reset:
- Receiver becomes RF ON.
- Previously RF ON restores its active mode.
- Previously RF OFF restores its last active mode for PDT015.
- Previously RF OFF restores fading mixed for PDT002/PDT005.
- Brightness memory persists.

Do not assume a short power interruption produces a full reset.

## 8. State model

Separate desired HA state from inferred physical state.

Track independently:
- Desired power.
- Desired/last requested active mode.
- Confirmed plug state and transition timestamps.
- Inferred RF power.
- Inferred current/remembered RF mode.
- Inferred white brightness.
- Inferred color brightness.
- Receiver connection status.
- Synchronization/operation status.

Represent unknown inferred properties explicitly, not as false, zero or an arbitrary default. Preserve known unrelated properties when invalidating state.

The primary HA light represents desired state. Diagnostics represent inferred state. State is always an estimate, never receiver-confirmed.

Persist desired state, brightness configuration and useful inferred state using HA-native storage. Restart/reload must be passive: no unsolicited RF commands or plug operations.

Restored RF estimates must not be presented as fresh observations. Conservatively invalidate properties that cannot be trusted across an unobserved interruption.

## 9. Normal operation

### With smart plug

Use physical power for normal OFF requests.

For ON:
- If plug OFF, ensure required OFF duration, turn it ON, confirm and respect startup delay.
- Use characterized reset behavior to establish receiver state.
- If plug already ON but receiver RF OFF, send the appropriate RF command to turn it ON.
- Establish requested active mode, using synchronization when necessary.
- Apply configured brightness enforcement when appropriate.

Avoid unnecessary commands and power cycles.

An explicit HA OFF request should turn off the plug even if the receiver is already RF OFF.

### Without smart plug

Use RF commands for power and mode control.

Plan the shortest valid command sequence from known state. Never blindly toggle an unknown power state or assume an unknown cyclic mode.

If a requested operation cannot be safely planned, provide an actionable synchronization-required error.

Calculate plans after acquiring the appropriate group lock, based on current state.

## 10. Brightness enforcement

For PDT015/PDT002 expose independent white/color enforcement switches and configuration numbers (1–13).

Default enforcement OFF. Retain configured brightness when disabled. Make the corresponding number unavailable while enforcement is disabled.

Changing these settings is passive: no immediate RF transmission.

Enforce brightness when the corresponding steady mode is requested or entered during an HA-controlled operation:
- Known brightness: transmit exact delta.
- Unknown brightness: send 12 commands toward the nearer saturating endpoint, then move to the desired level.
- Preserve the other mode's brightness estimate.

Do not transmit brightness adjustments in fading modes. Do not expose these entities for PDT005.

## 11. Shared RF identity isolation

Implement an integration-wide RF group manager and transmitter serialization.

Use a group lock covering the entire physical operation, not just RF submission. Separate transmitter locks prevent concurrent submissions through one selected transmitter. Maintain a consistent lock acquisition order.

Before transmitting to one tree:
1. Resolve all configured siblings sharing its RF identity.
2. Confirm their plug states.
3. Temporarily turn OFF powered non-target siblings.
4. Wait until every sibling is sufficiently powered down according to its own profile.
5. Execute the entire target sequence within one isolation window.
6. Wait for safe RF completion and required OFF durations.
7. Restore siblings that should be powered, respecting current state and external overrides.

Already-OFF siblings must stay OFF. Account for their residual power before transmitting.

Do not transmit if sibling isolation cannot be established.

Do not expose temporary sibling isolation as primary light OFF/ON transitions or make sibling lights unavailable solely because of isolation.

Account explicitly for RF OFF not surviving a complete power cycle. If a previously powered sibling was logically OFF, preserve its logical OFF state; prefer leaving its plug OFF rather than turning its lights on or initiating recursive isolation. Document this exception to restoring original plug state.

Restore powered, logically ON siblings using their remembered state. Do not issue unnecessary restorative RF commands.

Handle unavailable siblings, partial failures, external changes, concurrent requests, cancellation and unload. Cleanup must not abandon temporarily isolated siblings or blindly override newer external requests.

Do not implement group broadcast optimizations yet.

## 12. Synchronization

Expose two configuration buttons.

### Manual synchronization

One press sends one power-toggle command (PDT015) or NEXT command (PDT002/PDT005), with normal isolation and cooldown rules.

User repeats until the physical tree is OFF. Treat OFF as a user-established optimistic synchronization assumption; clearly document the required visual confirmation.

Support this operation without a smart plug. Preserve unrelated brightness estimates.

### Automatic synchronization

Available only with smart plug.

Keep target light unavailable during synchronization. Keep diagnostic entities accessible.

Use validated algorithms:
- PDT015: full AC reset, wait startup, select steady white.
- PDT002/PDT005: initial full AC reset, then four iterations of NEXT followed by full AC reset. Wait the required startup time after every power-up. This converges to fading mixed.

Apply normal isolation and production RF timing throughout the complete synchronization operation.

Explicit automatic synchronization leaves the tree in the canonical synchronized ON mode and updates desired state accordingly.

Internal synchronization invoked to fulfill another HA request continues from the canonical state to the originally requested power/mode.

Do not synchronize brightness unnecessarily. Use lazy brightness enforcement.

## 13. External changes

Original remote commands:
- Update inferred state where justified and update desired power/mode accordingly.
- Brightness commands update inferred brightness, not configured enforcement targets.
- RF OFF must NOT turn off the smart plug.
- Never retransmit merely because an original remote command was received.

External smart plug OFF:
- Update primary light to OFF.
- Preserve receiver memory estimates where justified.

External smart plug ON:
- Accept characterized power-cycle behavior and remembered state.
- Do not automatically send RF commands to restore previous desired mode.
- Invalidate uncertain properties after short or unobserved interruptions.

Distinguish internal power transitions from external switch operations. Do not rely exclusively on HA context propagation.

During isolation or synchronization, a genuine external remote command aborts the remaining command sequence. Allow in-flight RF transmission to finish, safely restore isolated siblings, and invalidate affected properties individually where reception or execution is ambiguous.

Apply remote commands only to potentially receptive trees. Fully isolated siblings cannot receive them; transitioning trees may have ambiguous reception.

A shared-address remote observation does not prove every powered tree received the command.

If a configured RF receiver disconnects continuously for more than 60 seconds, invalidate inferred RF state while preserving desired state and confirmed plug state. Cancel the timeout on timely reconnection. Reset partial decoding state across disconnected sessions.

A receiver outage alone does not disable transmission. Do not apply the outage policy to transmit-only installations.

## 14. HA entities

Use native HA platforms, translated names, standard entity categories, appropriate MDI icons and stable unique IDs.

### Controls

Primary light:
- Device name only (`_attr_has_entity_name = True`, name `None`).
- On/off and five effects.
- `ColorMode.ONOFF`, effect support.
- No brightness slider or color picker.
- Unavailable during synchronization.

### Configuration

- Manual synchronization — button.
- Automatic synchronization — button, only with plug.
- Enforce white brightness — switch, PDT015/PDT002.
- White brightness — number slider, PDT015/PDT002.
- Enforce color brightness — switch, PDT015/PDT002.
- Color brightness — number slider, PDT015/PDT002.

### Diagnostics

- RF power — binary sensor.
- RF mode — enum sensor.
- RF white brightness — sensor, PDT015/PDT002.
- RF color brightness — sensor, PDT015/PDT002.
- Supply power — binary sensor, only with plug.
- RF receiver — connectivity binary sensor, only with receiver.
- Synchronization status — sensor.

Enable diagnostic entities by default. Unknown inferred values must appear as unknown.

Entity availability should reflect actual dependencies and operation state, not unnecessarily disable unrelated controls or diagnostics.

Use model-specific device metadata.

## 15. Failure handling and lifecycle

Use bounded waits and translated HA errors. Never silently report a requested physical operation as successful if execution failed.

If a command may have partially executed, invalidate only affected inferred properties.

Do not blindly retry non-idempotent toggle, NEXT or brightness commands after ambiguous failures.

Ensure cancellation and unload safely finish or account for in-flight RF, restore isolated siblings, stop pending tasks/timers and detach subscriptions. Do not leave orphaned tasks or listeners.

Provide useful debug logging of RF identity, logical commands, encoded airtime, operation phases, plug transitions, isolation and uncertainty. Avoid excessive per-frame logging by default.

## 16. Tests

Use HA 2026.12.0, following Rhine's updated test infrastructure (`pytest-homeassistant[radio-frequency]`), Ruff and basedpyright.

Use mocked native RF entities, mocked switches and controlled time. Do not require physical hardware or real multi-second test sleeps.

Test at least:
- Exact RF encodings, frequencies, frame timing and repetition/cooldown calculations for every supported command.
- OEM waveform decoding, fragmented input, invalid complements, deduplication and echo suppression.
- Config/reconfigure flows, learning timeout/fallback, PSU defaults and all conflict combinations.
- Mode transitions, brightness saturation, independent brightness memory and lazy enforcement.
- Automatic synchronization convergence from every valid initial receiver state.
- Manual synchronization.
- Normal power control with and without plugs.
- Rapid power cycles and partially discharged supplies.
- Shared-address isolation in both directions and multi-command operations.
- Initially OFF siblings and RF-OFF-but-plug-ON siblings.
- Concurrent requests sharing RF identity or transmitter.
- RF failures, partial execution, unavailable switches and failed isolation.
- External remote/plug overrides during operations.
- RX timeout, reconnect, rename and provider reload.
- Passive restart, restoration, reconfigure, unload and removal.
- Stable HA entity IDs and model-dependent entity inventory.

Test invariants, not just expected happy-path calls.

## 17. Documentation and packaging

Follow updated Rhine repository conventions:
- `custom_components/harf_polygroup/`
- Manifest, strings/translations, icons and appropriate branding.
- README with Marketplace installation link, requirements, supported models, configuration, usage, synchronization and smart plug behavior.
- MIT license and existing HARF AI-generated/unofficial integration disclosure conventions.
- CI with pytest, Ruff, basedpyright and appropriate HA validation.
- Preserve both characterization documents; add the unvalidated xlarge profile and explain its extrapolated nature.

Repository URL:
https://github.com/twasilczyk/harf-polygroup

Issue tracker:
https://github.com/twasilczyk/harf-polygroup/issues

Marketplace URL:
https://my.home-assistant.io/redirect/marketplace_repository/?owner=twasilczyk&repository=harf-polygroup&category=integration

Do not fabricate hardware compatibility claims, test results or official Polygroup affiliation.

## 18. Execution

Inspect references and characterization documents, then implement the complete integration.

Do not stop at an architectural proposal or scaffold. Make reasonable, minimal implementation decisions where unspecified and document them.

Run tests, lint, formatting checks and type checks. Fix failures. Review concurrency, RF timing, power isolation and cleanup specifically before finishing.

Keep the code straightforward and maintainable. Avoid unrelated changes, speculative features, legacy compatibility and overengineering.

Do not publish releases or push commits automatically.

At completion, summarize implemented functionality, actual validation results, remaining limitations, and significant decisions that deviated from this specification.
