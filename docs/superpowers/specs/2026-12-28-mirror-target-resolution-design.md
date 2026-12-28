# Mirror target resolution design

**Status:** Revised after independent design review, revision 2

**Goal:** Allow a Mirror session to limit the largest encoded video canvas sent to AirPlay receivers while preserving the current receiver-negotiated behavior by default.

## Background

Mirror mode sends a physical monitor through the patched `doubletake` backend. The receiver and backend negotiate a canvas during connection setup. The application passes audio and volume options through the target-scoped control request, but it has no video-size policy. The existing `ResolutionDecision` model belongs to Virtual display mode, where a size controls creation and recreation of an owned desktop output.

The backend already prepares captures using the receiver canvas and groups captures by canvas and codec. Its control protocol has no per-connect resolution input, and its status stream records source and audio details without the encoded canvas used for the stream.

## Scope

The first version adds a launch-time maximum canvas policy.

- `auto` remains the default and preserves current receiver negotiation.
- `max_size` limits the largest encoded canvas to the configured width and height.
- The setting applies to every Mirror start in one application instance.
- The setting is carried independently for each target-scoped connection, so concurrent receivers may negotiate separate canvases in the backend.
- The actual encoded canvas is reported in typed stream readiness evidence and projected as a transient Mirror video-size readout.
- An installed backend without the new capability refuses a configured maximum before spawning a connect command.

The first version does not add per-receiver saved overrides, a settings panel, exact-size enforcement, physical-monitor mode changes, or any change to Virtual display resolution behavior.

## Configuration interface

`RuntimeConfig` gains a `mirror_video_policy` value. The value defaults to `MirrorVideoPolicy(max_size=None)`.

`MirrorVideoPolicy` is a frozen domain value with one optional `Size` field named `max_size`. A configured maximum must have positive even width and height within the existing `Size` bounds. Even dimensions match the encoder's frame requirements and keep validation deterministic.

The application adds this argument.

```text
--mirror-max-resolution WIDTHxHEIGHT
```

The parser accepts `auto` only through omission. A supplied value must contain one `x`, two decimal positive integers, even dimensions, and values accepted by `Size`. Malformed values produce the normal argparse error and the application does not compose a runtime.

This is a process configuration. It does not enter receiver records or durable session preferences. A new application invocation is required to change it.

## Policy authority and lifecycle retention

`ManagerDeps.mirror_video_policy` is the single authoritative policy for the application instance. Runtime composition installs the value from `RuntimeConfig`, including when a test dependency bundle is supplied. The default dependency bundle carries the auto policy.

The presenter receives no independent policy that can diverge from `ManagerDeps`. A Mirror `StartRequest` does not carry an override. Direct manager starts, presenter starts, queued mode switches, audio-decision continuations, endpoint replacement, daemon recovery, and reconnect all read the same immutable manager policy.

`TransportPort.start_stream` gains a keyword-only `mirror_video_policy` argument. Both `MirrorLifecycle._begin_stream` and the composed `ReconnectLifecycle._begin_stream` pass `deps.mirror_video_policy` on every acquisition. The policy is retained across fresh operation IDs and transport leases. Virtual lifecycle calls always pass the auto policy.

This arrangement prevents a queued request or a reconnect path from dropping the launch policy. It also prevents a caller from smuggling a different per-receiver policy through a `StartRequest`.

## Domain and transport interfaces

`DoubleTakeTransport` stores the policy on its private stream record and uses it for the initial connect and every credential-retry connect. Reconnect uses the immutable manager policy and therefore retains the same maximum.

`ConnectPayload` gains `max_resolution: Size | None` and an optional `attempt_id`. A capped start must supply the operation UUID rendered as an opaque text token for backend correlation. Auto starts on legacy and volume-only profiles omit the token to preserve their existing argv. `CredentialPayload` gains the same `max_resolution` and `attempt_id` fields so a credential submission cannot silently drop the requested limit or settle a different attempt. The relay start-options record carries the value through the credential prompt lifecycle.

`DisconnectPayload` gains an optional `attempt_id` and a typed `resolution_failure_ack` flag. For capped cleanup, the attempt ID is always the original capped start operation ID retained in the stream context or `StreamHandle.start_operation_id`. It is never the later Stop operation ID. Auto cleanup on legacy and volume-only profiles continues to use the existing empty payload.

`StreamHandle` gains an optional `video_size`. The value is populated only when the backend reports valid encoded dimensions during readiness. Existing fakes and older backends may leave it absent.

## Backend control contract

The recognized extended `doubletake-ctl` surface gains target-scoped options.

```text
connect [target] [--audio on|off] [--volume <0-100>] [--max-resolution WIDTHxHEIGHT] [--attempt-id OPAQUE-ID] [PIN-or-password]
disconnect [target] [--attempt-id OPAQUE-ID] [--resolution-failure-ack]
```

`--attempt-id` is required whenever `--max-resolution` is present. A resolution-capable backend may accept it without a cap only for credential resume, where it must equal the existing stream snapshot. The disconnect attempt ID is required for capped cleanup and failure acknowledgement. Auto starts and cleanup omit both options on older supported profiles and retain the current argv.

The sender advertises a new `target-resolution` capability token. The Python backend contract enables the new feature only when the complete recognized control surface and this token are present. Existing legacy and volume-only backends remain usable for `auto` starts.

When `max_resolution` is present, the control adapter emits the option only for a backend that proves `target-resolution`. If the proof is absent, the adapter returns `unsupported_operation` before invoking `doubletake-ctl`. Auto starts emit no resolution option and retain the current argv on every older supported profile.

The carried backend patch adds a target-scoped `max_resolution` object and an `attempt_id` to the daemon request. Auto is represented only by omission of `max_resolution`. The object contains exactly the integer members `width` and `height`. Explicit `null`, a partial object, extra members, booleans, strings, fractions, odd dimensions, nonpositive dimensions, values above 16384, duplicate options, and malformed `WIDTHxHEIGHT` text are rejected before a stream is allocated. The same validation runs in the ctl parser and the daemon socket decoder.

These are the canonical request envelopes. Auto uses the legacy shape and carries no attempt token. Capped starts carry the same opaque attempt ID through the initial connect and credential resume. Capped cleanup uses this exact envelope.

```json
{"cmd":"connect","target":"192.0.2.10"}
{"cmd":"connect","target":"192.0.2.10","max_resolution":{"width":1920,"height":1080},"attempt_id":"<opaque-operation-id>"}
{"cmd":"connect","target":"192.0.2.10","pin":"<credential>"}
{"cmd":"connect","target":"192.0.2.10","max_resolution":{"width":1920,"height":1080},"attempt_id":"<opaque-operation-id>","pin":"<credential>"}
{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"<opaque-operation-id>","resolution_failure_ack":true}
```

The final capped form retains an existing capped snapshot only with an identical pair and attempt ID. An original auto stream cannot acquire a cap through credential resume. The final credential argument remains the only secret-bearing argument and its existing redaction index remains exact.

The daemon snapshots the maximum and attempt ID on stream creation. A credential resume must omit the maximum to retain the original stream snapshot or repeat an identical maximum and attempt ID. A changed, newly introduced, or explicitly cleared maximum is rejected as a stale start option. This rule is independent of the audio and volume option gate.

For a capped stream, every status stream row contains the exact `attempt_id` alongside the target and state. Auto rows on older compatible profiles may omit it. Capped readiness never accepts a row without the matching attempt ID.

The backend status response adds `video_width` and `video_height` to each stream when the encoded canvas is known. The Python status decoder accepts the pair only when both values are positive even integers within bounds. Partial or malformed pairs are treated as absent.

The status response also carries an optional `resolution_failures` array. Each entry contains exactly `target`, `attempt_id`, and `code`. `code` is the closed value `resolution_unsupported`. A failure entry is published atomically when the failed worker detaches its stream, after the backend finishes its internal failed-start cleanup. It remains visible until the transport consumes the matching target-and-attempt entry and sends an exact attempt-aware disconnect acknowledgement. The acknowledgement retires only that failure record. If acknowledgement is uncertain, the record remains and the transport retains the exact cleanup obligation with `cleanup_timeout` precedence. Target replacement performs the same exact acknowledgement for the retired attempt. A later attempt uses a new attempt ID and cannot consume, clear, or inherit the old entry. The failure entry is target-local and does not change the interpretation of another stream row.

The attempt-aware disconnect payload contains the original capped start ID and `resolution_failure_ack=true`. The backend applies it to the exact `(target, attempt_id)` pair. If that active attempt still owns a stream, it stops that stream. If internal failed-start cleanup already detached it, the same request retires only the matching failure record. It returns one of `active_stopped`, `failure_acknowledged`, `already_retired`, or `attempt_mismatch`, together with the requested attempt ID. `already_retired` is success for a repeated request after a lost reply and cannot acknowledge or stop a newer attempt. `attempt_mismatch` changes nothing. A newer same-target attempt remains untouched in every case.

The capability matrix records `target_resolution` separately from `target_volume`, source reporting, source completeness, and private ownership gates. The new exact control table is included in credential-relay proof. A missing resolution token disables only capped starts. An old valid table continues to prove auto starts and its existing relay behavior.

The recognition matrix is explicit.

| Control evidence | Auto starts | Capped starts | Credential relay |
| --- | --- | --- | --- |
| Legacy table with its existing required evidence | Allowed | Refused before ctl dispatch | Existing behavior |
| Source table with its existing source tokens | Allowed | Refused before ctl dispatch | Existing behavior |
| Volume table with `target-volume` and source/schema tokens, without `target-resolution` | Allowed with existing argv | Refused before ctl dispatch | Allowed with existing argv |
| Third table with all existing required tokens and `target-resolution` | Allowed with existing argv when no cap is set | Allowed with the new option | Allowed with the new option |
| Any table missing an existing required volume/schema/source token | Existing whole-surface refusal | Refused | Refused |
| Old table advertising `target-resolution` | Existing exact-recognition result only | Refused | Existing result only |
| Changed signature or summary, missing row, negated scope, or unknown extra token | Existing exact-recognition refusal | Refused | Refused |

Public tokens continue to grant no ownership, keyring, or physical-source authority.

## Deterministic canvas selection

Auto uses the existing receiver and codec selection path unchanged.

For a configured maximum, the backend first resolves the receiver and codec candidate using its existing setup information. It then applies an aspect-preserving fit inside the maximum box.

For a selected candidate `(W, H)` and maximum `(MW, MH)`, the scale is

```text
min(1, MW / W, MH / H)
```

The resulting width and height are floored to the nearest positive even integers. Aspect ratio is preserved up to independent even-pixel rounding. Each axis is reduced by less than two pixels from its ideal scaled value. A candidate that would produce a dimension below two pixels is invalid.

For example, a `1920x1080` candidate inside `1000x1000` produces `1000x562`. A portrait candidate is treated by the same formula. If no valid fitted candidate remains, the backend returns `resolution_unsupported` and enters target-local failed-start cleanup.

The backend uses the largest valid fitted canvas from the resolved candidate. The resulting effective dimensions are the values used for capture preparation, encoder startup, capture-group lookup, and status reporting.

The same fit is applied after refreshed receiver information, after automatic HEVC-to-H.264 fallback, and after a credential Digest setup retry. A fallback never exceeds the configured maximum. The effective canvas is not published until the encoder reports the dimensions used for the stream.

The capture-group key continues to include effective width, effective height, and codec. Different effective canvases remain isolated. Equal effective settings may share a group. Stopping or failing one member of a shared group preserves other members and unrelated groups.

## Readiness and evidence

A configured maximum changes the readiness contract. Auto may preserve the existing tolerance for older backends that omit encoded-size telemetry. A capped start must obtain one current status row for the exact target with `state=streaming` and a valid `video_width` and `video_height` pair satisfying both maximum bounds before publishing ready.

Row selection happens before resolution validation. The transport filters status rows by exact target and current attempt ID. Other targets are ignored for this start's readiness and refusal decisions. A valid matching row succeeds even when other targets have streaming, credential, or failure rows. Duplicate matching rows are invalid. If only foreign rows are present, the transport continues within the same bounded budget. An exact-target asynchronous failure entry settles the attempt independently.

Missing or malformed size evidence waits within the existing bounded readiness budget. A valid smaller canvas succeeds. An oversized pair, duplicate matching rows, a stale status for a retired attempt, or an expired verification produces a typed target-local refusal. A configured start never reports success from an aggregate status field, portal source geometry, another target's row, or a provisional receiver canvas.

The final `StreamHandle.video_size`, ready event, and returned acquisition result are created from the same current target observation. The transport rechecks target identity, endpoint generation, daemon identity, operation, lease, cancellation, and ownership around every status await. The handle is finalized before publication, so later telemetry cannot change the handle's equality identity.

An asynchronous setup failure is delivered through the exact current status `resolution_failures` entry. The transport consumes only an entry whose target and attempt ID match the pending stream, then sends the attempt-aware disconnect acknowledgement using the original capped start ID before retiring the local failed-start obligation. It does not use the later Stop operation ID. The exact acknowledgement response or an idempotent `already_retired` response is required for successful record retirement. The entry maps to the domain's `unsupported_mode` diagnostic and ends the affected start under the unchanged intent without automatic retry. Existing cleanup runs first. A cleanup uncertainty or failed acknowledgement escalates to `cleanup_timeout` and retains the exact obligation. Other targets and shared capture groups continue independently.

The credential-success observer uses the same verified readiness result. A matching status row with `state=streaming` can advance credential observation, but it cannot produce a visible `connected` report while a capped attempt still lacks valid size evidence. The report becomes `connected` only after the same target, attempt, daemon, operation, and lease have emitted the verified ready event. A resolution refusal suppresses or replaces an earlier success report. Credential marker retirement and cleanup settlement remain independent and may finish with `not_observed_streaming` or `outcome_unknown` when the stream fails verification.

The transport uses attempt-aware cleanup for every capped path that can leave a stream active or a failure record pending, including cancellation, local readiness timeout, asynchronous resolution refusal, ordinary Stop, endpoint replacement, and daemon recovery. Cleanup verification for a capped attempt uses the exact acknowledgement response and does not require the target to have no row at all. A newer same-target attempt may remain active without keeping the original obligation uncertain.

## Mirror and Virtual observation boundaries

`StreamHandle.video_size` is Mirror encoded-canvas evidence. The session snapshot adds a transient `mirror_video_size` field for the active Mirror projection. It is excluded from durable session encoding and defaults to `None` when an old or restarted session is loaded. The existing `observed_resolution` field remains the verified owned-output size for Virtual display mode.

Mirror success copies `StreamHandle.video_size` into `mirror_video_size`, including overwriting an older value with `None` when a current auto attempt has no telemetry. Stop, a new start, and a reconnect with absent telemetry clear or replace the transient value according to the current attempt. Virtual success never writes it.

The presenter and pane projection expose the value as a read-only `Encoded Mirror size` field with an `Unknown` state. It never becomes a resolution-picker candidate, a `ResolutionDecision`, a Virtual mismatch, a Virtual recreation choice, or a remembered preference. Virtual creation, reconfiguration, and remembered-resolution persistence remain byte-compatible in meaning.

## Data flow

1. The CLI parses `--mirror-max-resolution` into `RuntimeConfig.mirror_video_policy`.
2. Runtime composition installs that immutable value on `ManagerDeps`.
3. Every Mirror lifecycle acquisition reads the manager policy, including reconnect and recovery continuations.
4. `DoubleTakeTransport` stores it on the stream and creates `ConnectPayload.max_resolution` and the current `attempt_id`.
5. Credential relay retries reconstruct the same payload with the same maximum and attempt ID or omit the maximum to retain the original snapshot.
6. The target-scoped backend command carries the option into the daemon's active stream.
7. The daemon validates the request, applies the deterministic fit after every setup/fallback path, and reports the effective encoded canvas or a correlated asynchronous failure.
8. Transport readiness filters the exact current target row, verifies the cap, and creates `StreamHandle.video_size`.
9. The credential observer waits for the same verified ready event before reporting success.
10. Mirror session state records the value in the transient `mirror_video_size` projection.

The policy does not alter source selection, physical-source verification, trust fencing, cleanup ownership, or Virtual display lifecycle.

## Failure behavior

- Invalid CLI syntax stops startup through argparse.
- A configured maximum with an older backend produces `unsupported_operation` before connect dispatch.
- A malformed or stale daemon request produces a fixed invalid-input refusal with no stream allocation.
- A backend that cannot find a supported canvas under the maximum records a target-and-attempt-correlated `resolution_unsupported` status failure, performs failed-start cleanup, and does not request automatic retry.
- A malformed request is rejected immediately as `invalid_input`. There is no asynchronous `resolution_invalid` code. The asynchronous schema contains only `resolution_unsupported`.
- Missing or malformed encoded size evidence waits for the bounded readiness deadline during a capped start. It then fails closed with the same target-local resolution diagnostic.
- An oversized reported pair fails closed even when its syntax is valid.
- A credential status row cannot display connection success before the matching verified ready event.
- A receiver or endpoint replacement keeps the same launch policy and re-applies it to the new target with a new attempt ID.
- The default auto policy produces the same control argv and backend behavior as the current implementation.

## Testing strategy

Tests will cover the policy value and CLI parser, runtime propagation, manager authority, presenter composition, both Mirror lifecycle start paths, transport forwarding, credential retry retention, reconnect retention, and concurrent target isolation.

Backend contract tests will cover the new capability token, the exact third connect and attempt-aware disconnect tables, argv construction, refusal when the capability is absent, raw socket request validation, exact JSON member rules, credential-resume invariants, matching attempt IDs on stream rows, malformed status dimensions, target-and-attempt-correlated refusal records, exact failure acknowledgement outcomes, repeated acknowledgement after a lost reply, newer same-target attempts, mismatched IDs, and valid status dimensions. Transport tests will prove that readiness creates `StreamHandle.video_size` only from the matching current target row and that a cap violation cannot become a retry loop. They will also prove that capped cleanup uses the original start operation ID across Stop, cancellation, local timeout, replacement, and recovery.

The carried Go patch will include producer tests for request decoding, per-stream maximum handling, attempt-ID propagation, attempt-aware disconnect, exact active-stream and detached-failure outcomes, repeated acknowledgement after a lost reply, newer same-target attempt isolation, mismatched attempt refusal, aspect-preserving even fit, refreshed receiver information, automatic HEVC-to-H.264 fallback, Digest setup retry, capture-group separation, effective-size status reporting, asynchronous target failure records, unsupported limits, and credential resume behavior.

Composition tests will start Mirror through the manager, reconnect through the composed reconnect handler after endpoint and daemon replacement, exercise a queued mode switch, and observe the same policy on actual transport calls. Virtual starts will prove they retain auto behavior. UI and storage tests will prove that transient Mirror telemetry remains outside Virtual candidate selection and durable preference writes.

Credential-flow tests will hold the original acquisition pending while the observer receives matching streaming rows with missing, malformed, oversized, and eventually valid smaller dimensions. They will assert the visible notice, actor state, final handle, ready event, cleanup, and marker settlement. A visible `Connected` report is forbidden until the matching verified ready event.

Concurrent status tests will cover a valid requested row alongside another target, only a foreign row followed by the requested row, a foreign oversize or refusal alongside a valid requested row, duplicate requested rows among unrelated streams, and two target-local asynchronous failures. Foreign rows never produce a refusal for the requested target.

Documentation will update the CLI help, README, operations guide, backend compatibility matrix, and carried-patch provenance.

## Acceptance criteria

- Running without `--mirror-max-resolution` passes all existing Mirror behavior unchanged.
- Running with `--mirror-max-resolution 1920x1080` emits a target-scoped max-resolution option only when the backend proves support.
- Credential submission, endpoint replacement, daemon recovery, and reconnect preserve the configured maximum and attempt correlation.
- Two simultaneous targets can use different effective canvases without sharing the wrong capture group.
- A valid current backend status response exposes the actual encoded canvas through `StreamHandle.video_size` and the transient Mirror projection.
- A capped start cannot publish ready or display credential success without valid current size evidence within the maximum.
- A later setup refusal is delivered through a target-and-attempt-correlated status record.
- Foreign target rows do not refuse a valid requested start.
- Unsupported, unverified, malformed, or unsatisfiable resolution behavior fails closed with no silent fallback or unlimited automatic retry.
- Mirror telemetry cannot populate Virtual resolution choices or saved preferences.
- The complete offline test suite passes.
