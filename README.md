# Polygroup Trees for Home Assistant

<img src="custom_components/harf_polygroup/brand/icon.png" width="128" alt="Polygroup Trees icon">

Control one Christmas tree per configuration entry using a native Home Assistant RF transmitter. The primary light shows the requested power and effect. An optional receiver tracks original remote commands, and a dedicated smart plug enables automatic synchronization and independent control of trees that share an RF address.

> [!WARNING]
> This unofficial integration is mostly AI-generated. Review and test it with your installation. Use at your own risk. Polygroup has no affiliation with this project.

## Installation

[![Open in Home Assistant Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=twasilczyk&repository=harf-polygroup&category=integration)

Use Home Assistant **2026.12.0 or newer**. Open the Marketplace link or add this repository from **Settings → Marketplace → Add from link**. Install, restart Home Assistant if prompted, then open **Settings → Devices & services → Add integration → Polygroup Trees**.

## Supported remote identities

| Remote model | Measured address | Required OOK transmit frequency | Brightness |
| --- | --- | --- | --- |
| PDT-015-08 | `1012` | 433.895000 MHz | 13 levels |
| PDT-002-29V | `0738` | 433.929360 MHz | 13 levels |
| PDT-005-3V | `55AA` | 433.980000 MHz | Fixed |

Compatibility is limited to these three characterized combinations. Use a transmitter exposing a `radio_frequency` entity with the exact listed frequency. For remote tracking, select a native OOK receiver already tuned to hear your remote. Discovery accepts advertised ranges within 500 kHz of a supported frequency. Actual receive bandwidth and range depend on the hardware. The integration leaves receiver tuning to the provider.

## Configuration

1. Choose a transmitter. Keep the suggested receiver, choose another, or clear the receiver field.
2. With a receiver, press an original remote button within 30 seconds. If learning times out, retry or select the model manually. Transmit-only installations go directly to model selection.
3. Optionally select the switch that supplies **only this tree**. Select its power supply by the label on the adapter. The defaults are 8 W for PDT005, 26 W for PDT002 and 48 W for PDT015. The 100 W option uses conservative **unvalidated extrapolated timings**.
4. Configure each physical tree separately. Shared addresses require a different smart plug on every tree, including entries that are currently disabled or unloaded. A plug can serve only one entry across the integration.

Use **Reconfigure** to change the radios, smart plug, and power supply on one screen. The power supply selection is ignored when no smart plug is selected. Device identity and the IDs of retained entities follow the physical tree's config entry. A registry rename of the same hardware keeps its binding.

If a configured entity is deleted, **Settings → Repairs** identifies the missing binding. Use **Reconfigure** to select its replacement. A missing transmitter can prevent the tree from loading, a missing receiver stops remote tracking, and a missing switch prevents safe plug control or shared-address isolation. Temporary provider outages can recover with the same binding.

If a smart plug reports before its relay changes, enable **Additional smart plug delay** in Home Assistant's entity settings. The number is disabled by default and appears on the tree device's **Configuration** card once enabled. The delay defaults to 0 ms and accepts values up to 10,000 ms in 100 ms steps. Changes take effect after any active operation for that RF address, including sibling restoration. Reconfiguring the same plug keeps its value. Replacing or removing the plug resets it to 0 ms.

The delay gives the relay more time from each reported transition. An optimistic switch report can still be wrong. The integration relies on the provider's reported state and has no independent relay feedback.

## Daily use

The light supports five effects in receiver order: **Steady white**, **Fading white**, **Steady color**, **Fading color** and **Fading mixed**. Turning on without selecting an effect uses the pending selection or last established effect. With a plug, turning off disconnects AC even if the remote already switched the lights off. Without a plug, the integration sends the shortest sequence it can plan from the estimated RF state. An unknown toggle or cycle position can require synchronization.

The light shows one toggle when its power state is known and separate on/off controls when the estimate is unknown. A smart plug can go off and back on immediately when the receiver was known to be RF on. If turning on relies on an AC reset, the integration waits for the remaining reset time. RF commands still observe the supply's startup time and the receiver's command spacing.

The light shows an accepted power or effect target immediately, including when the receiver must step through several modes. RF and supply diagnostics still show the estimates or observations from each physical step. Power and effect service calls wait for the physical operation, and an interrupted operation reconciles the light with the state still known.

PDT015 and PDT002 expose a dimmer on the main light in **Steady white** and **Steady color**. Each mode remembers its own brightness across effect changes and power cycles. HA maps its slider to 13 receiver levels. If the current level is unknown, the slider stays usable with no displayed value. Original remote presses update the estimate when possible. Fading effects and PDT005 use on/off controls.

Brightness changes require an explicit HA request. A `light.turn_on` call can select a steady effect and set its brightness together. If the call selects a fading effect, the effect takes precedence. A brightness-only call in a fading effect asks you to select a steady effect first. Brightness zero turns the light off.

With a known level, an adjustment sends only the commands needed to reach the target. An unknown level can require up to 18 commands to reach the nearer endpoint and then the target. HA shows the accepted target immediately and completes the brightness service call before the RF adjustment finishes. A combined request establishes power and effect first. The RF brightness diagnostics show the inferred level as commands complete. If an adjustment fails or is abandoned, the light returns to the latest estimate or shows the brightness as unknown.

Rapid slider changes coalesce to the latest target. Power, effect and synchronization requests can stop remaining brightness commands after the current burst completes. Trees sharing an RF address may still need to wait for supply isolation and restoration.

On upgrade, HA removes the former brightness switches, configuration numbers and their saved settings. The light and RF diagnostic entities retain their IDs. Automations can set brightness with `light.turn_on`.

## Synchronization

- **Manual synchronization** sends exactly one original power-toggle or NEXT press. Watch the tree and press again until the lights go dark. Every press sets HA's optimistic assumption to RF OFF, so visual confirmation is essential. This works with or without a plug.
- **Automatic synchronization** requires a plug. The primary light becomes unavailable during synchronization and the diagnostics stay accessible. PDT015 power-cycles and selects steady white. PDT002 and PDT005 power-cycle, then repeat NEXT followed by a complete power cycle four times to reach fading mixed. Leave the plug and remote alone until synchronization ends. An explicit button press leaves the tree on in that mode. Synchronization started by a light request continues to the requested effect.

## Shared addresses and external control

During an RF sequence, the integration temporarily turns off powered siblings, waits for each supply to discharge, and restores power after the last burst has safely finished and each minimum reset time has elapsed. During isolation, their primary lights retain intended power, effect and any applicable brightness control. The supply diagnostic reports the temporary OFF state. Already-off plugs stay off. A powered sibling whose lights were logically off stays unplugged, because a complete AC reset would light it up again. Every configured sibling must be loaded and its switch must have a known state before RF can be sent.

If a sibling fails to restore, its status becomes **Interrupted** and its light reconciles with the observed supply. Valid receiver memory can remain known while the supply is off. Check the switch and use an explicit light request to recover. The integration still attempts to restore other safely isolated siblings, and any valid result from the primary RF operation is retained.

An observed external switch change takes precedence. A remote press or competing plug operation can interrupt a sequence at a command boundary. A remote OFF command leaves the plug powered. External AC restoration accepts the receiver's own reset behavior. Short or unobserved interruptions can leave its power or mode uncertain.

## Reading the diagnostics

**Synchronization status** reports **Unknown** when RF power or the active mode is unknown. **Synchronizing** means a power or mode synchronization is in progress. In a known steady effect on a dimmable model, **Brightness unknown** identifies missing brightness information for that effect. An explicit brightness adjustment then shows **Synchronizing brightness** until it reaches the requested level. The light stays interactive throughout brightness recovery. **Estimated** means HA has an estimate for the current state. **Interrupted** indicates an operation failed, and **Restored** identifies a retained estimate backed by continuous supply-off evidence. A switch can confirm supply power is off while internal RF state is still unknown.

**RF power**, **RF mode** and the two model-dependent brightness values are estimates of receiver state and memory. RF mode can retain the last active mode while RF is off. **Supply power** reports the switch separately. **RF receiver** shows the optional radio connection. A continuous receiver outage of 60 seconds clears current RF estimates while retaining desired state and plug observations. Transmission remains possible where the operation can be planned safely.

Neither a received remote frame nor a successful RF submission acknowledges what a physical tree did. Native RF completion uses estimated encoded airtime plus a frame-period margin after submission returns. Missed commands, unobserved remote presses and unusually delayed provider execution can cause estimates to drift. An identical remote press overlapping a local burst or its echo window can be indistinguishable from an echo.

Restart and reload restore established power and effect passively. HA saves the two RF brightness estimates independently, including unknown values. RF diagnostics start unknown across an unobserved interruption. During a reload within the same HA session, receiver memory can be retained if the same switch stayed continuously off, the supply had already discharged, and the supply profile and relay delay still match. Synchronization establishes power and mode. Explicit dimming can recover unknown brightness.

A newly configured tree starts with unknown RF state and assumed-state light controls, even if HA already knows that its smart plug is off. The supply power diagnostic reports the plug independently.

## Capturing receiver or learning problems

Polygroup accepts full waveforms and receiver-delimited callbacks matching the captured PDT002 and PDT005 frame shapes. Some receivers omit the long header pulses. Decoding those callbacks still requires the full timed payload, a valid stop pulse, and an idle suffix. The integration uses the expected frame count and cadence to bridge missing or corrupted repeats and correlate late observations across receivers.

When receivers miss different frames, omit the header, or deliver callbacks with substantial delay, two identical presses can look like one repeat train. Polygroup treats a plausible repeat as part of the train unless it sees evidence of a new press. Heavy losses or delivery delays can still hide a press or make a surviving repeat look like a new one. Check the physical tree and synchronize if the estimates drift.

Enable the integration's debug logger in Home Assistant:

```yaml
logger:
  logs:
    custom_components.harf_polygroup: debug
```

1. Start learning with the same receiver and settings that failed. Note the remote model, button, receiver model, firmware version, and receiver idle setting if known.
2. Give the original remote one short press at a time. Capture three presses at least two seconds apart. Include a working PDT015 press with the same receiver if available. Keep all `RX receiver=…` lines from before the first press to at least a second after the last one, along with the decoded, rejected, and learning completion lines. Keep each signed `pulses=[…]` array and its callback timestamp intact.
3. If learning fails, finish setup using manual model selection and the same receiver. Repeat the presses in normal operation and capture the `purpose=operation` lines. Keep the learning session through its timeout, even if it logged no RF callbacks.
4. If the dialog still spins after `Learning complete`, note whether the browser received `data_entry_flow_progressed` for that flow and whether its next flow request returned the menu or power form. Share the event and response status without credentials.

## Measurements and development

The [RF characterization](docs/protocol-characterization.md) and [power characterization](docs/power-characterization.md) describe the tested equipment, measured limits and selected timings. The integration test suite uses HA 2026.12.0, mocked native radios and switches, and controlled time. The [original build prompt](docs/build-prompt.md) and [development log](progress.md) record the design history.

With Python 3.14 and a virtual environment active, run:

```sh
pip install -r requirements_test.txt
pytest -q
ruff check .
ruff format --check .
basedpyright
```

[MIT license](LICENSE). Copyright © 2026 Tomasz Wasilczyk.
