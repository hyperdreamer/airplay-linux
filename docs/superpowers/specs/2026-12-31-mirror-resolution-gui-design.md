# GUI Mirror Maximum Resolution

Date 2026-12-31

Status Draft for user review

## Purpose

Expose the existing instance-wide Mirror maximum resolution in the dashboard Settings button. The GUI value is saved for later launches and becomes effective after restarting AirPlay Linux.

## Approved interaction

The toolbar Settings button opens a native settings dialog. Its Mirror video section has two choices.

- **Automatic** uses receiver negotiation and represents `MirrorVideoPolicy()`.
- **Set a maximum** accepts width and height in pixels. Each dimension must be even and between 2 and 16384, matching the existing Mirror policy validation.

The dialog explains that the policy applies to every Mirror session in the app instance. It notes that an explicit `--mirror-max-resolution WIDTHxHEIGHT` launch argument takes priority. Saving a valid value writes the application setting and closes the dialog only after durable publication succeeds. The dashboard then shows a restart-required notice. The current runtime continues using the Mirror policy loaded at startup for all starts and reconnects. The saved GUI value takes effect on the next launch when no explicit CLI maximum overrides it.

The setting is app-wide and shared across receivers and sessions. Choosing Automatic clears a previously saved cap.

The approved visual is [the settings flow mockup](assets/mirror-resolution-setting-flow.png).

## Effective policy

Startup resolves the policy in this order.

1. An explicitly supplied `--mirror-max-resolution WIDTHxHEIGHT` argument.
2. A valid saved GUI setting.
3. Automatic receiver negotiation when no saved GUI setting exists.

The command-line parser must distinguish an omitted option from an explicit value so the saved GUI setting can be used only when the option is omitted. Continue accepting `--mirror-max-resolution WIDTHxHEIGHT` with its current validation.

## Persistence and composition

Add a typed application-settings record containing the optional Mirror maximum. Persist it as `application-settings.json` under the configured `state_root`, using the existing `AtomicFiles` publication path. Version 1 of the record has a strict shape with `schema_version` and `mirror_max_resolution` fields. The Mirror maximum is either `null` or an object with integer `width` and `height` fields.

The production composition loads the setting before constructing `RuntimeConfig`. The normal XDG state root is used by default, and `--state-root` selects the corresponding alternate settings file. The runtime gives the same settings store to the presenter so the Settings dialog can save changes.

The persistence model holds one application-level setting. Receiver records continue to hold per-device preferences, and session records continue to hold session state. The existing shared `MirrorVideoPolicy` remains fixed for the lifetime of a runtime, which is why a saved GUI change takes effect on the next launch.

## Error handling

A missing settings file means Automatic. An invalid or unreadable saved record produces a clear warning, then startup uses an explicit CLI value when present or Automatic otherwise. Preserve the record so the user can inspect or replace it.

The dialog validates dimensions before attempting a write. On persistence failure it stays open and shows an error. It shows the saved and restart-required notice only after the storage layer confirms a successful write.

## Verification

Tests cover the settings record's missing, round-trip, invalid-data, and failed-write cases. Startup tests cover automatic defaulting, use of a saved value, explicit CLI precedence, and `--state-root` selection. UI tests cover Settings-button access, dialog values, dimension validation, save success, and visible persistence errors. An integration test verifies that a saved GUI value reaches `RuntimeConfig` on a subsequent launch while an already-running stream keeps its existing configuration.
