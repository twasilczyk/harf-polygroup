# Polygroup Trees for Home Assistant

<img src="custom_components/harf_polygroup/brand/logo.png" width="320" alt="Polygroup Trees">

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

Use **Reconfigure** to replace a radio or plug, clear optional hardware or change the power supply. Device identity and the IDs of retained entities follow the physical tree's config entry. A registry rename of the same hardware keeps its binding.

## Daily use

The light supports five effects in receiver order: **Steady white**, **Fading white**, **Steady color**, **Fading color** and **Fading mixed**. Turning on resumes the last requested effect. With a plug, turning off disconnects AC even if the remote already switched the lights off. Without a plug, the integration sends the shortest sequence it can plan from the estimated RF state. An unknown toggle or cycle position can require synchronization.

The light shows one toggle when its power state is known and separate on/off controls when the estimate is unknown. A smart plug can go off and back on immediately when the receiver was known to be RF on. If turning on relies on an AC reset, the integration waits for the remaining reset time. RF commands still observe the supply's startup time and the receiver's command spacing.

On the two brightness-capable models, enable **Enforce white brightness** or **Enforce color brightness** and set the corresponding level from 1 to 13. Enabling enforcement or moving the slider adjusts a powered tree immediately in the matching steady mode. With the tree off, in another effect, or at an unknown mode, HA saves the level for the next matching operation. The original remote changes the estimate independently of the configured level.

Unknown brightness can require up to 18 commands to reach a known endpoint and then the target. A new power or effect request takes priority over the remaining adjustments. A burst already submitted finishes before power is cut, and shared trees complete any required isolation cleanup.

## Synchronization

- **Manual synchronization** sends exactly one original power-toggle or NEXT press. Watch the tree and press again until the lights go dark. Every press sets HA's optimistic assumption to RF OFF, so visual confirmation is essential. This works with or without a plug.
- **Automatic synchronization** requires a plug. The primary light becomes unavailable during synchronization and the diagnostics stay accessible. PDT015 power-cycles and selects steady white. PDT002 and PDT005 power-cycle, then repeat NEXT followed by a complete power cycle four times to reach fading mixed. Leave the plug and remote alone until synchronization ends. An explicit button press leaves the tree on in that mode. Synchronization started by a light request continues to the requested effect.

## Shared addresses and external control

During an RF sequence, the integration temporarily turns off powered siblings, waits for each supply to discharge, and restores power after the last burst has safely finished and each minimum reset time has elapsed. Their primary lights retain their desired state during isolation. Already-off plugs stay off. A powered sibling whose lights were logically off stays unplugged, because a complete AC reset would light it up again. A powered, logically on sibling normally resumes its remembered mode after AC restoration. Every configured sibling must be loaded and its switch must have a known state before RF can be sent.

An observed external switch change takes precedence. A remote press or competing plug operation can interrupt a sequence at a command boundary. A remote OFF command leaves the plug powered. External AC restoration accepts the receiver's own reset behavior. Short or unobserved interruptions can leave its power or mode uncertain.

## Reading the diagnostics

**RF power**, **RF mode** and the two model-dependent brightness values are estimates of receiver state and memory. RF mode can retain the last active mode while RF is off. **Supply power** reports the switch separately. **RF receiver** shows the optional radio connection. A continuous receiver outage of 60 seconds clears current RF estimates while retaining desired state and plug observations. Transmission remains possible where the operation can be planned safely.

The trees provide no acknowledgment. A remote observation can reach several powered trees, and delayed echoes can look like original presses. An identical remote press overlapping a local burst or its echo window is indistinguishable from an echo. Native RF completion uses estimated encoded airtime plus a frame-period margin after submission returns. Unusually delayed provider execution, missed commands and unobserved external actions can cause drift.

Restart and reload restore desired state and brightness configuration passively. Current RF diagnostics start unknown across an unobserved interruption. During a reload within the same HA session, receiver memory can be retained if the same switch stayed continuously off and the supply had already discharged. Synchronization status labels this state **Restored**. Use the synchronization controls if the physical tree and HA disagree.

## Measurements and development

The [RF characterization](docs/protocol-characterization.md) and [power characterization](docs/power-characterization.md) describe the tested equipment, measured limits and selected timings. The integration test suite uses HA 2026.12.0, mocked native radios and switches, and controlled time.

With Python 3.14 and a virtual environment active, run:

```sh
pip install -r requirements_test.txt
pytest -q
ruff check .
ruff format --check .
basedpyright
```

[MIT license](LICENSE). Copyright © 2026 Tomasz Wasilczyk.
