# Mirror target resolution implementation specification

## 1. Authority, scope, and baseline

This document implements the approved instance-wide Mirror maximum-canvas policy in [the design](2026-12-28-mirror-target-resolution-design.md). It defines required future implementation behavior. It contains no implementation or live-backend acceptance claim.

The inspected application revision is `8aefbb1a21e88170a068823fd587fa19f6edcdfc`. The design SHA-256 is `7bef085f1211e1e5d9546fba510525c3ba2c9c207605c8906a85c489fd988824`. The final design review is `reports/design-review-5.md`. Its M5-01 clarification is resolved in section 8.

The inspected carried chain has these identities.

| Patch | SHA-256 |
| --- | --- |
| `0001-capture-report-selected-source.patch` | `622ecded534be335557b61332cd66d57cecfdea869abc00f5e58f6f75a84d687` |
| `0002-status-report-selected-source.patch` | `0927e2d24abf63f413441a3a291c545288eb09e7b3dca102d3f328bb4b764dc7` |
| `0003-capability-tokens.patch` | `482e7ec85940b35381686730ae248b491065bfc66d28ec449b62717e0d803567` |
| `0004-target-volume.patch` | `d5d3359c93fcaf408e7495053de029194c47c193b5e1bf1a33d2466eafaae5c5` |

Add the resolution producer as `vendor/doubletake/0005-target-resolution.patch`, applied after 0001 through 0004. Preserve the existing patches as provenance inputs. The measured peeled upstream base is `e18f85d07f74a3b9d49f448762d28f3b7feb3938`. Some historical fixture comments contain `e18f85d07f74a3b9d49f448762d28f3f7feb3938`. Preserve historical evidence while using the measured identity for new patch application records.

### 1.1 Fixed decisions

| ID | Required decision |
| --- | --- |
| D01 | Omission selects auto. `MirrorVideoPolicy(max_size=None)` is the default everywhere. |
| D02 | One immutable `ManagerDeps.mirror_video_policy` controls every Mirror acquisition in the application instance. |
| D03 | The public option is `--mirror-max-resolution WIDTHxHEIGHT`. A supplied `auto` value is invalid. |
| D04 | Maximum dimensions are even integers from 2 through 16384 inclusive. Existing generic `Size` semantics remain unchanged. |
| D05 | Virtual acquisitions explicitly use auto. Mirror telemetry never changes Virtual resolution authority. |
| D06 | Capped acquisition requires independently proved `BackendFeatures.target_resolution`. Missing support returns `unsupported_operation` before connect dispatch. |
| D07 | A capped attempt uses `str(start_context.operation_id)` throughout connect, credential resume, status, refusal, and cleanup. |
| D08 | Capped readiness requires a current exact-target, exact-attempt streaming row and verified encoded dimensions within both limits. |
| D09 | The only asynchronous resolution failure code is `resolution_unsupported`. Its domain diagnostic is `unsupported_mode`. |
| D10 | Every capped cleanup uses attempt-aware disconnect with the original Start ID. A later Stop ID never replaces it. |
| D11 | Successful exact cleanup requires an attempt-correlated completion response. Another active attempt at the target does not invalidate that response. |
| D12 | Daemon-lifetime completion evidence makes an applied acknowledgement retryable after its reply is lost, including while a newer attempt is active. |
| D13 | `StreamHandle.video_size` and `SessionSnapshot.mirror_video_size` are transient observations. Durable session and receiver schemas retain their existing meaning. |
| D14 | Historical accepted legacy/source/volume help profiles retain their existing auto and relay recognition behavior. The new third ctl table has the closed token rules in section 4. |
| D15 | Resolution refusal is terminal for the unchanged start intent. Cleanup uncertainty takes `cleanup_timeout` precedence and permits exact cleanup retry. |

D12 supplies the server retention mechanism requested by M5-01. D14 resolves a source-level compatibility detail explicitly. Existing `test_volume_unknown_tokens_grant_nothing_and_legacy_omission_stays_false` accepts unrelated advertisement tokens without promoting authority. Preserve that result for historical tables. Apply the design's unknown-token refusal to the new third table. An old table advertising `target-resolution` gets its existing recognition result and never gains capped support.

### 1.2 Preserved guarantees and non-goals

Preserve source verification, complete portal geometry, physical-monitor correlation, helper-owned output exclusion, receipt-backed daemon ownership, endpoint generations, lease and operation fencing, credential-marker durability, trust fencing, ordered resource release, audio policy, volume semantics, and independent concurrent receivers.

This work adds no per-receiver maximum preference, settings panel, live policy change, exact-size requirement, physical-monitor mode change, sender-wide resolution flag, new source selector, receiver-mode inference, transactional pairing feature, remembered trust guarantee, or background retry loop for an unsupported maximum. Public capability tokens provide no private ownership, keyring, or physical-source authority.

The same-user cooperative ownership boundary remains documented. Resolution evidence does not attest compositor pixels or authenticate the receiver.

## 2. Separate interfaces and handoffs

Treat each row as a separate producer/consumer contract. Tests must cross each boundary with its actual representation.

| Boundary | Producer | Consumer | Handoff contract |
| --- | --- | --- | --- |
| Application arguments | `app.parse_args`, `_roots` | `RuntimeConfig` | Validate text before runtime composition and construct one immutable domain policy. |
| Composition | `_compose_production`, `build_runtime` | `ManagerDeps`, composed manager | Install config policy before handlers, persistence, and startup recovery bind to dependencies. |
| Actor acquisition | Mirror, Virtual, composed reconnect lifecycles | `TransportPort.start_stream` | Pass the explicit policy with the current target, source, audio, operation, and lease. |
| Typed control | `DoubleTakeTransport` | `PublishedDoubletakeProfile`, `PublishedDoubletakeControl` | Pass typed maximum and original attempt ID independently of the current cleanup or credential-submission context. |
| Process argv | profile | `doubletake-ctl` | Target first, fixed option order, credential last, exact secret index, explicit private socket. |
| Daemon socket | ctl parser and daemonclient | `decodeControlRequest`, daemon | Encode omission distinctly from null. Revalidate all new fields on direct socket input before allocation or credential delivery. |
| Status producer | daemon and encoder | Python `decode_status` | Publish stream attempt identity, actual encoded size, and separately keyed asynchronous failures. Preserve legacy aggregate projection. |
| Readiness | status decoder and source verifier | transport acquisition | Select the exact observation, enforce the policy and freshness, finalize the handle, emit ready, and return that same handle. |
| Credential observer | `read_credential_status` and actor completions | Mirror credential lifecycle | Raw streaming observation settles marker evidence separately. Visible capped success additionally requires matching verified transport readiness. |
| Reconnect lifecycle | `compose_reconnect_handlers` | transport and actor projection | Read the manager policy on every fresh Mirror acquisition. Never reconstruct it from saved requests or telemetry. |
| Cleanup | retained stream/start owner | ctl, daemon, actor cleanup | Release only the original attempt. Keep local obligations until an exact completion response or existing exact daemon-termination authority proves release. |

A parsed option alone proves no daemon behavior. A connect reply proves acceptance only. A valid JSON size alone proves no current attempt. A credential command reply proves no readiness. A retired backend record alone does not retire the application's local obligation without a correlated response.

## 3. Domain types, CLI, and composition

### 3.1 Domain additions

Add and export the following frozen, keyword-only domain value from `domain/resources.py`. Import it from its defining module, following the current `airplay_linux.domain` package convention.

```python
@dataclass(frozen=True, kw_only=True)
class MirrorVideoPolicy:
    max_size: Size | None = None
```

`max_size=None` means auto. A present value must have exact type `Size`. Reject mappings, tuples, strings, booleans, and objects that merely expose dimension attributes with `TypeError("mirror maximum must be a Size or None")`. `Size` already rejects non-exact integers and values outside 1..16384. Additionally reject either odd dimension with `ValueError("mirror maximum dimensions must be even")`. Thus the admitted range for each maximum axis is 2..16384 inclusive. Do not tighten `Size` globally, since Virtual behavior uses that type independently.

Add these defaulted fields.

| Owner | Field | Validation |
| --- | --- | --- |
| `runtime.RuntimeConfig` | `mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()` | Exact domain type or `TypeError("mirror video policy must be a MirrorVideoPolicy")`. |
| `session.engine.ManagerDeps` | `mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()` | Same exact-type validation. Dependencies remain frozen. |
| `domain.operations.StreamHandle` | `video_size: Size \| None = None` | Exact `Size` with positive even axes in bounds, or `None`. Invalid type raises `TypeError`, invalid parity raises `ValueError`. |
| `domain.records.SessionSnapshot` | `mirror_video_size: Size \| None = None` | Same validation as `StreamHandle.video_size`. |
| `backend.contract.BackendFeatures` | `target_resolution: bool = False` | Existing exact-boolean capability validation. |
| `domain.relay.RelayStartOptions` | `mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()` and `attempt_id: str \| None = None` | Exact policy type and the attempt rules below. |

Do not add a video policy or encoded size to `StartRequest`, `SavedReceiver`, `ResolutionDecision`, or `ReceiverCapabilities`. Do not add a presenter-owned configuration value.

### 3.2 Transport signature

Update `domain/ports.py`, `DoubleTakeTransport`, `FakeTransport`, and every test implementation to accept this signature.

```python
async def start_stream(
    self,
    target: ReceiverTarget,
    source: CaptureSource | None,
    audio_policy: AudioPolicy,
    context: OperationContext,
    *,
    initial_volume: VolumeLevel | None = None,
    mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy(),
) -> Result[StreamHandle]
```

An invalid policy passed across the adapter boundary returns `Err(invalid_input)` before stream allocation, registry admission, or control I/O. A `VirtualOutputSource` with a non-auto policy returns `Err(invalid_input)` before I/O. The lifecycle must already have supplied auto for Virtual.

`FakeTransport` records `mirror_video_policy` in each `start_stream` call and retains existing event, lease, and cleanup semantics. A default fake may return `video_size=None`. Capped success tests must script actual size evidence and a matching ready event where that event is part of the tested contract.

### 3.3 CLI grammar

Add one optional argument to `app.parse_args`.

```text
--mirror-max-resolution WIDTHxHEIGHT
```

Use an argparse type converter producing `MirrorVideoPolicy`. The namespace member is `mirror_max_resolution`, defaulting to `MirrorVideoPolicy()`. `_roots(args)` passes it as `RuntimeConfig.mirror_video_policy` for both default and overridden roots.

Accept exactly an ASCII `[0-9]+x[0-9]+` token, with one lowercase `x`, no whitespace, and values satisfying the domain policy. Each operand contains at most 19 ASCII digits, including leading zeros. Leading zeros are accepted and normalize numerically. Re-emitted dimensions use canonical decimal text without leading zeros. Reject supplied `auto`, uppercase `X`, multiplication signs, signs, decimals, exponents, underscores, non-ASCII digits, missing operands, multiple separators, zero, odd axes, values above 16384, and any operand with 20 or more digits. Guard integer conversion errors with the same fixed argparse diagnostic.

The fixed converter message is `mirror maximum resolution must be WIDTHxHEIGHT with even dimensions from 2 to 16384`. Raise `argparse.ArgumentTypeError` with that text, without echoing untrusted content. Argparse exits 2. Validation precedes `_run_guarded`, `build_runtime`, an instance lock, or operational I/O. The option is parsed consistently for read-only invocations, which remain read-only.

The help text states `maximum encoded Mirror canvas WIDTHxHEIGHT for every Mirror session in this instance (default: receiver negotiation)`. There is no per-target CLI syntax.

### 3.4 Composition and manager authority

`_compose_production(config, ...)` passes `config.mirror_video_policy` into `ManagerDeps` before `compose_manager(deps)`.

In the injected-dependency branch of `build_runtime`, apply adapter overrides first, then replace the dependency bundle's policy with the config policy before constructing any manager, persistence object, or startup recovery object. Perform replacement only when the policy value differs so the existing default-auto dependency identity test remains valid. Config wins even when an injected bundle carries a different non-auto value. All composed consumers receive the same resulting dependency object.

Direct `compose_manager(deps)` uses the value already in `deps`. `SessionRig` continues to default to auto and supports replacing its immutable dependency bundle for capped tests. The presenter submits the existing `StartRequest` without independently resolving policy.

### 3.5 Every acquisition site

| Site | Required policy |
| --- | --- |
| `MirrorLifecycle._begin_stream` | Capture `self.deps.mirror_video_policy` and pass it to transport. |
| `ReconnectLifecycle._begin_stream` in Mirror mode | Capture the same manager value after choosing the current target and fresh lease. Pass it inside the existing `_with_backend_events` acquisition. |
| `VirtualLifecycle._begin_stream` | Explicit `MirrorVideoPolicy()`. |
| `ReconnectLifecycle._begin_stream` in Virtual mode | Explicit `MirrorVideoPolicy()`. |

Cover initial starts, selected-source and desktop capture, queued `ConfirmSwitch` continuations, `RetryAudio` and `StartVideoOnly` before readiness, pairing continuations, network reconnect, endpoint replacement, and daemon recovery. Preserve the existing audio and remembered-volume selection logic. A fresh acquisition changes operation and lease identities while preserving the instance policy.

Production composition rebinds Mirror continuations through `ReconnectLifecycle`, which inherits `VirtualLifecycle`. Editing only `MirrorLifecycle._begin_stream` is insufficient. Tests must exercise `runtime.compose_manager` and `build_runtime` in addition to standalone lifecycle factories.

## 4. Capability recognition and the third ctl table

### 4.1 Exact published table

Add `_RESOLUTION_CTL_COMMANDS` alongside `_PINNED_050_CTL_COMMANDS` and `_VOLUME_CTL_COMMANDS`. It contains the volume table with exactly these changed `connect` and `disconnect` signatures. The producer prints the complete table below under the existing usage header and `Commands:` section.

```text
  status                              Show daemon state and all active streams
  discover                            Discover AirPlay devices on the network
  devices                             List cached discovered devices
  connect [target] [--audio on|off] [--volume <0-100>] [--max-resolution WIDTHxHEIGHT] [--attempt-id OPAQUE-ID] [PIN-or-password]  Start mirroring (to target IP, or first free device)
  volume <0-100> [target]             Set mirrored audio level (all streams, or only the given IP)
  audio off [target]                  Close mirrored audio (all streams, or only the given IP)
  pin <PIN-or-password>               Submit pairing credentials for a waiting device
  disconnect [target] [--attempt-id OPAQUE-ID] [--resolution-failure-ack]  Stop mirroring (all streams, or only the given IP)
  mute [target]                       Mute mirrored audio (all streams, or only the given IP)
  unmute [target]                     Unmute mirrored audio (all streams, or only the given IP)
```

Retain `Usage: doubletake-ctl [-socket path] <command> [args]` and the existing `-socket` flag row. Signature comparison uses the existing parser's separation of padding from arguments. The signature contents, row inventory, connect summary, and new-table summaries above are exact. Duplicate rows, missing rows, an extra command row, changed operand order, alternate summaries, and negation refuse the new table. Scope is proved on each of disconnect, mute, unmute, volume, and audio independently. The new disconnect signature must be admitted by its own branch in the scope predicate. A generic `arguments == "[target]"` requirement would incorrectly disable the third table's `multi_target` and `target_mute`.

Update `_credential_relay_proven` to recognize all three full tables while requiring the same exact `_PINNED_050_CONNECT_SUMMARY`. No targetless `pin` command is ever emitted by the application.

### 4.2 Sender advertisement

The fifth patch adds no sender flag. It extends the existing `-capabilities` output to these exact bytes, ending with a newline and exiting 0 before daemon construction.

```text
capabilities-v1
status-source
status-source-complete
target-volume
target-resolution
```

Keep existing profile names `doubletake-0.5` and `doubletake-0.5+source`, chosen from the sender help surface. Do not invent a resolution profile name. `_TARGET_RESOLUTION_TOKEN` is `"target-resolution"`.

For the new table define the required base token set as `{"capabilities-v1", "status-source", "target-volume"}`. `status-source-complete` remains a separate source-completeness proof. The new table's allowed token vocabulary is that base set plus `status-source-complete` and `target-resolution`.

`target_resolution` is true only with the exact new table, an accepted sender flag set, all required base tokens, and `target-resolution`. The resolution token alone never grants volume, source completeness, multi-target behavior, relay, or a private capability.

### 4.3 Complete recognition matrix

In this table, source help means the exact pinned sender flags plus `capabilities`. All historical gates and refusal precedence continue to apply.

| Ctl evidence and advertisement | Auto and relay | Capped starts | Public feature result |
| --- | --- | --- | --- |
| Legacy table and pinned sender, with existing accepted evidence | Existing behavior | Pre-dispatch `unsupported_operation` | Existing profile, `target_resolution=false`. |
| Legacy table and source sender with schema/source tokens | Existing behavior | Pre-dispatch refusal | Existing source profile. Completeness requires its independent token. |
| Volume table with schema/source/volume tokens | Existing argv and behavior | Pre-dispatch refusal | Existing profile, `target_volume=true`, `target_resolution=false`. |
| New table with base tokens and `target-resolution` | Existing auto argv and relay options | Allowed | Existing sender-derived profile, `target_volume=true`, `target_resolution=true`. |
| New table with base tokens but no `target-resolution` | Allowed with auto argv | Pre-dispatch refusal | `target_volume=true`, `credential_relay=true`, `target_resolution=false`. |
| New table without `status-source-complete`, with all other required tokens | Public auto/relay and capped surface recognized | Surface allowed, subject to existing physical-source composition gate | `source_reporting_complete=false`. No physical-source authority is manufactured. |
| New or volume table missing schema, source, or volume token | Whole-surface refusal | Refused | `doubletake-unknown`, all public feature booleans false. |
| Source sender without required schema/source tokens | Existing whole-surface refusal | Refused | Unknown profile. |
| Legacy table advertising `target-volume` | Existing incoherent-pair refusal | Refused | Unknown profile. |
| Legacy or volume table additionally advertising `target-resolution` | Existing table recognition result only | Refused | `target_resolution=false`. The token cannot substitute for the new signatures. |
| New table with an unknown extra advertisement token | Whole-surface refusal | Refused | Unknown profile. |
| Historical table with unrelated extra tokens | Existing non-promoting recognition result | Refused | Preserve existing tests and private gates. |
| Any third-table signature/summary mutation, negated or borrowed scope, duplicate/missing/extra row, or unknown sender surface | Whole-surface refusal | Refused | Unknown profile. |

A missing resolution token disables capped starts alone when the remaining surface is coherent. A half-installed sender/ctl pair never gains resolution support from a version string. Help probing remains bounded and read-only.

Keep `BackendFeatures.target_resolution` separate from `target_volume`, `source_reporting`, `source_reporting_complete`, `physical_source`, `virtual_source`, `owned_daemon_control`, and `keyring`. `derive_composition_capabilities` must retain its value while deriving private capabilities. No new general `CapabilityReport` boolean is required for this launch-time option. A configured cap must not globally disable Virtual mode or receiver discovery.

## 5. Typed control payloads and argv

### 5.1 Payload definitions

Extend `ConnectPayload` and `CredentialPayload` with these defaulted fields.

```python
max_resolution: Size | None = None
attempt_id: str | None = None
```

Add this frozen keyword-only payload and include it in `BackendPayload` and every profile's payload admission inventory.

```python
@dataclass(frozen=True, kw_only=True)
class DisconnectPayload:
    attempt_id: str | None = None
    resolution_failure_ack: bool = False
```

`max_resolution` uses the same exact type, bounds, and parity rules as `MirrorVideoPolicy.max_size`. Attempt IDs are opaque protocol tokens. The accepted token grammar is ASCII `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Python generates canonical hyphenated lowercase UUID text from the original `OperationId`. The Go producer validates the token grammar without interpreting UUID versions or deriving any authority from the text.

A present maximum requires an attempt ID. A token without a maximum is accepted only by the credential-resume payload and daemon path described in section 6. Initial application `ConnectPayload` must carry both or neither. A `DisconnectPayload` with `resolution_failure_ack=True` requires an attempt ID. A present token for application capped cleanup always sets the flag true. Exact booleans are required, with integer 0/1 rejected. `DisconnectPayload()` may normalize to the existing auto empty-payload mapping. Supplying `EmptyPayload` remains supported for auto cleanup.

Constructors validate their own types. `try_argv` and transport entry points also validate before dispatch, since callers can bypass ordinary construction. Invalid input returns fixed `invalid_input`. Missing feature proof returns `unsupported_operation` and performs no process or ownership I/O.

`ConnectPayload.credential` retains its existing refusal in the generic public connect path. Only `CredentialPayload` through the dedicated credential runner can supply the final secret. `source` retains its current public-profile restrictions.

### 5.2 Fixed option order

The canonical application argv begins with `("doubletake-ctl", "-socket", socket_path)`. Its remainder follows these forms.

```text
connect TARGET
connect TARGET --audio on --volume 30
connect TARGET --max-resolution 1920x1080 --attempt-id A
connect TARGET --audio on --volume 30 --max-resolution 1920x1080 --attempt-id A
connect TARGET --audio off --max-resolution 1920x1080 --attempt-id A
connect TARGET CREDENTIAL
connect TARGET --audio on --volume 30 CREDENTIAL
connect TARGET --audio on --volume 30 --max-resolution 1920x1080 --attempt-id A CREDENTIAL
disconnect TARGET
disconnect TARGET --attempt-id A --resolution-failure-ack
```

`A` denotes the original capped Start ID. `--audio`, `--volume`, `--max-resolution`, and `--attempt-id` appear in that order when present. The maximum and ID are independent of the volume-option gate. A capped connect with no audio options still emits both resolution options. Disabled audio cannot carry an initial volume. A remembered volume never creates resolution support.

A credential retry from the application repeats the snapshotted maximum and attempt ID. The raw daemon protocol also permits omission of the maximum to retain the snapshot. If using that retain form through `CredentialPayload`, emit `--attempt-id A` before the credential and validate that the payload belongs to an already snapshotted capped attempt. Initial connects never use that form.

`ProfileCommand.secret_indices` is empty for initial connect, disconnect, and every other non-credential command. For relay submission it equals exactly `(len(argv) - 1,)`. With only cap and attempt options the credential index is 9. With both audio and volume options as well it is 13. Derive the index after constructing the complete vector. Preserve the credential's exact bytes as one argv element, including permitted internal or surrounding whitespace. Existing rejection of an empty, NUL-bearing, or dash-prefixed unrepresentable credential remains. Do not add shell quoting or a shell subprocess.

The execution argv reaches only the credential process boundary. `ProfileCommand`, `CommandSpec`, journals, test call records, errors, activity exports, and repr projections retain only the existing fixed redaction token at that index. New option operands are non-secret and must never displace the credential index.

### 5.3 Profile and adapter responsibilities

`PublishedDoubletakeProfile.try_argv` checks `features.target_resolution` before emitting any resolution/attempt option. The new disconnect mapping is target-required and feature-gated. Missing target refuses before I/O. Legacy disconnect retains target-only argv and its current decoder. Update `ApplicationContractProfile` admission and deterministic fakes to exercise the new typed payloads without changing its fixture-only provenance or granting installed-backend authority.

Keep `BackendOperation.connect` and `BackendOperation.disconnect`. No new global disconnect operation is introduced. Both remain in `FENCE_REQUIRED_OPERATIONS`. Pass the existing `dispatch_fence` and receipt-backed `ownership_proof` unchanged through wrappers. Authorize against the exact daemon, re-evaluate after every adapter-owned await, and confirm the same authority after the reply. The attempt token supplements this authority.

Credential submission retains `CredentialDispatchFailure` classification and the marker-before-dispatch ordering. Invalid resolution options are `no_spawn` failures when caught locally. A complete daemon rejection is an acknowledged negative reply. A lost, partial, timed-out, or malformed reply stays uncertain. None of those outcomes alone publishes `connected`.

## 6. Raw daemon requests and validation

### 6.1 Producer types and wrappers

Add an `airplay.VideoSize` value with exported `Width int` and `Height int` members and lowercase `width`/`height` JSON tags. Add `MaxResolution *airplay.VideoSize` and `AttemptID string` to `daemon.Request` with `omitempty` tags `max_resolution` and `attempt_id`. Add `ResolutionFailureAck bool` with `resolution_failure_ack,omitempty`. The presence-aware decoder must distinguish omitted members from explicit null or false even though the decoded request uses pointer/string/bool fields.

Retain `daemonclient.Client.Connect` and `ConnectWithAudio` as legacy omission-preserving wrappers. Add these request wrappers.

```go
func (c *Client) ConnectWithOptions(target string, port int, pin string, audio *bool, volume *int, maximum *airplay.VideoSize, attemptID string) (*daemon.Response, error)
func (c *Client) DisconnectAttempt(target, attemptID string, resolutionFailureAck bool) (*daemon.Response, error)
```

Copy pointer values into the request. The new ctl connect parser calls `ConnectWithOptions`. The disconnect parser calls the existing target-only method for legacy arguments and `DisconnectAttempt` for an attempt-aware request. The socket transport continues to send one JSON request and decode one JSON response using the explicitly selected socket.

Add `parseMaxResolution(value string) (*airplay.VideoSize, error)` and `parseDisconnectArgs(args []string) (daemon.Request, error)`. Extend `parseConnectArgs(args []string) (daemon.Request, error)`. All parsing completes before `daemonclient.New` or socket dialing. Invalid syntax exits ctl with status 1 and a fixed credential-free message. The application parser's status 2 behavior is independent.

### 6.2 Canonical request envelopes

These are complete minimal request examples. The existing optional `audio`, `volume`, and `port` members retain their current meaning where allowed.

```json
{"cmd":"connect","target":"192.0.2.10"}
```

```json
{"cmd":"connect","target":"192.0.2.10","max_resolution":{"width":1920,"height":1080},"attempt_id":"00000000-0000-4000-8000-000000000001"}
```

```json
{"cmd":"connect","target":"192.0.2.10","pin":"<credential>"}
```

```json
{"cmd":"connect","target":"192.0.2.10","audio":true,"volume":30,"max_resolution":{"width":1920,"height":1080},"attempt_id":"00000000-0000-4000-8000-000000000001","pin":"<credential>"}
```

```json
{"cmd":"connect","target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","pin":"<credential>"}
```

The last envelope is valid only as a resume of that existing capped attempt. The application normally repeats both options. A newly allocated auto start has no attempt ID.

```json
{"cmd":"status"}
```

```json
{"cmd":"disconnect","target":"192.0.2.10"}
```

```json
{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","resolution_failure_ack":true}
```

The placeholders in credential examples describe test data and must never be copied to diagnostic records.

Initial connect acceptance retains the existing response shape. For one accepted connecting target, it is

```json
{"ok":true,"state":"connecting","device":"192.0.2.10","has_audio":false,"audio_muted":false}
```

A successful credential-resume reply for that target is

```json
{"ok":true,"state":"connecting","device":"192.0.2.10","device_ip":"192.0.2.10","has_audio":false,"audio_muted":false}
```

The state remains the existing aggregate and may reflect another concurrent stream. These replies carry neither final size evidence nor a failure-acknowledgement receipt. Capped correlation and readiness come from the later exact status row. A positive credential reply remains only a complete command reply.

### 6.3 Exact validation rules

Apply the following checks both in ctl parsing and `decodeControlRequest`. Recheck typed requests in `handleConnect` and `handleDisconnect` before side effects, since package tests and other Go callers may invoke handlers directly.

1. `max_resolution`, when present, is an object with exactly `width` and `height`, each a JSON integer in 2..16384 and even. Reject null, missing or extra members, duplicate members, booleans, strings, fractions, exponential numeric notation, arrays, and overflow.
2. A maximum requires a nonempty explicit target and valid attempt ID. Resolution-aware requests never use first-free-device or targetless credential selection.
3. Reject duplicate ctl options, missing operands, `--name=value` variants, out-of-order options, unknown dash options, multiple credentials, and any option after the credential. Duplicate `--attempt-id` is invalid even when operands are identical. Retain existing bare target and final credential compatibility.
4. Reject explicit null or malformed attempt IDs. A resolution-aware connect accepts only `cmd`, `target`, `port`, `pin`, `audio`, `volume`, `max_resolution`, and `attempt_id`. An attempt-aware disconnect accepts only `cmd`, `target`, `attempt_id`, and `resolution_failure_ack`. Reject unknown top-level members and duplicate occurrences of any member in these forms, including duplicate credential/audio members. Detect duplicates before unmarshalling into a map loses the evidence. Historical auto requests without new fields retain their existing unrelated-field compatibility.
5. Connect cannot carry `resolution_failure_ack`. Disconnect cannot carry `max_resolution`, `pin`, `audio`, `volume`, or `port` when using the new attempt-aware form. The only new disconnect members are its target, attempt ID, and acknowledgement flag.
6. A present acknowledgement flag must be the JSON boolean `true` and must accompany a valid target and attempt. Reject false, null, numbers, and strings. An ID-only raw disconnect is allowed as an exact active-attempt stop, but it cannot retire a detached resolution failure. The application always requests the true form for capped cleanup.
7. New fields on unrelated commands are invalid. Strict validation of these fields runs even when no audio/volume field is present. Do not leave them behind the current audio-specific early return in `decodeControlRequest`.
8. Explicit null never clears an existing maximum. Auto is expressed by omission only. Existing audio and volume validation remains independent and is also enforced if those members are present.

For new-field structural errors, return this fixed negative response and allocate no stream, worker, capture group, credential channel delivery, or attempt-completion record.

```json
{"ok":false,"state":"idle","has_audio":false,"audio_muted":false,"error":"invalid_input","code":"invalid_input"}
```

The `state` is the current aggregate when available, with `idle` used before a daemon-state snapshot. Add `code,omitempty` to `Response` for this closed immediate error classification. Never echo a credential or rejected dimension text. Python maps a valid immediate `code=invalid_input` rejection on the new connect/disconnect surface to `ErrorCode.invalid_input`. Malformed response framing remains `dependency_incompatible` or the existing process failure classification.

### 6.4 Snapshot and credential resume

An initial capped start snapshots a copied `maxResolution` and `attemptID` onto `activeStream` under `d.mu` before map publication and worker registration. Daemon `Config` and another stream's options remain unchanged. Register any completion channel before the entry becomes visible.

For credential resume, use this matrix under the same mutex before setting `state=connecting`, clearing the prompt, or delivering the credential.

| Existing stream | Resume options | Result |
| --- | --- | --- |
| Auto | Neither resolution member | Retain auto and existing relay behavior. |
| Auto | Maximum or attempt ID introduced | Fixed stale-start-options refusal, no mutation or credential delivery. |
| Capped A | Maximum omitted, exact A supplied | Retain copied maximum and A. |
| Capped A | Identical maximum and exact A | Retain copied maximum and A. |
| Capped A | Missing A, different A, changed maximum, explicit clear, malformed member | Refuse without changing the snapshot or consuming the prompt. |
| No active stream | Maximum and fresh attempt supplied, with optional upfront credential | Allocate an ordinary new capped attempt. |
| No active stream | Attempt only, even with credential | Refuse. It cannot silently create an unlimited stream. |

Use `code="invalid_input"` and fixed `error="stale_start_options"` for a well-formed request that tries to change an existing snapshot. Reject reuse of an admitted retired `(target, attempt_id)` with the same fixed code and `error="attempt_reused"`. Both map to `invalid_input`, carry no secret, and leave other attempts untouched.

Audio and volume snapshots retain their existing comparison rules. Passing one comparison never bypasses resolution comparison. Failed credential resume leaves the maximum, attempt ID, state, prompt generation, and channel availability unchanged.

## 7. Backend fitted canvas and actual-size production

### 7.1 Required sizing interface

Add these pure functions in the carried AirPlay package.

```go
func ValidateVideoSize(size VideoSize) error
func FitVideoSize(candidate VideoSize, maximum *VideoSize) (VideoSize, error)
```

`ValidateVideoSize` enforces the configured even-size bounds. `FitVideoSize` returns the candidate unchanged for `maximum=nil`, preserving auto's existing selection and normalization path. For a present maximum, use the resolved candidate selected by the existing `ReceiverInfo.selectVideo` path. The candidate must have positive axes. Invalid selection, impossible fit, or an encoder's refusal of the fitted canvas returns an error identifiable by `errors.Is(err, airplay.ErrResolutionUnsupported)`. Add that sentinel. Its public asynchronous code is fixed independently of wrapped internal errors.

For candidate `(W,H)` and maximum `(MW,MH)` define

```text
s = min(1, MW/W, MH/H)
FW = 2 * floor((W*s)/2)
FH = 2 * floor((H*s)/2)
```

Compute equivalent integer-rational arithmetic with checked 64-bit intermediates. Choose the minimum of ratios `1/1`, `MW/W`, and `MH/H` by cross multiplication. Floor each scaled axis to its even integer once. Do not truncate the ratio before multiplication, independently clamp each original axis, round up, or force a below-two result to two. Reject `FW<2` or `FH<2`. No upscaling occurs. Both axes are at most their original candidate and the configured bound. Aspect ratio is preserved up to independent flooring, with each axis reduced less than two pixels from its ideal scaled length.

| Candidate | Maximum | Fitted result |
| --- | --- | --- |
| `1920x1080` | `1000x1000` | `1000x562` |
| `1080x1920` | `1000x1000` | `562x1000` |
| `1280x720` | `1920x1080` | `1280x720` |
| `3840x2160` | `1920x1080` | `1920x1080` |
| `1920x1080` | `2x2` | Unsupported because the ideal height floors below two. |

Use the largest such even fit for the resolved candidate. Preserve the existing receiver/codec candidate precedence. The fitted dimensions are used for capture preparation, encoder limits, capture-group keys, and the separately named effective-size status pair. The actual encoded pair is reported separately and alone supplies readiness telemetry, `StreamHandle.video_size`, and the Mirror readout. Neither pair is substituted for the other. The feature adds no search through unrelated resolutions, alternate aspect ratios, or physical monitor modes.

### 7.2 Setup and fallback ownership

Add `MaxResolution *VideoSize` to `airplay.StreamConfig`. Deep-copy it with the per-stream audio intent at setup entry. In `Daemon.connectAndStream`, construct a local `streamCfg` from the immutable entry snapshot and assign that copied maximum before both calls to `SetupMirrorWithCalibratedVideoPreparation`, including the Digest retry closure.

In `setupMirrorSession`'s `prepareVideo` closure, apply the fit inside `prepareSelection` after each receiver/codec selection and before calling `prepareVideoCapture`. Reapply it to refreshed post-control or post-audio receiver information, to automatic HEVC selection, to media-first H.264 selection, and to automatic HEVC-to-H.264 fallback. Preserve the existing one-Digest-retry boundary and setup cleanup. A late Digest challenge after accepted session creation retains its current non-retryable semantics.

`prepareVideoCapture` receives fitted dimensions. `getOrStartPreparedCaptureGroup`, `StartWithContextAndCodec`, and `normalizedVideoCaptureKey` use those dimensions and the selected codec. Existing key fields `maxWidth`, `maxHeight`, and `codec` retain their names. A capped invalid or incomplete pair must never enter `normalizedVideoCaptureKey`'s unconstrained zero-size branch.

`connectAndStream.prepareVideo` currently keeps an already-started same-codec group when setup later reports a different canvas. For capped starts, reuse is allowed only when the retained group's effective fitted key equals the current fitted key. Otherwise release only the pending entry's association, preserve other group members, prepare/select the new fitted group, and re-establish its source and encoder evidence before publishing the session. Preserve the existing auto branch. A Digest retry or receiver-info refresh cannot reuse an obsolete canvas merely because its codec matches.

A failed HEVC preparation must release the entry's failed preparation/group association before the H.264 attempt. The fallback uses the same cap and attempt ID, with the existing codec-selection rules. It never drops the cap, switches to an unconstrained capture, or modifies daemon-wide configuration.

### 7.3 Encoded-size evidence

The current `MirrorSession.videoWidth/videoHeight` are updated from encoded H.264 SPS during streaming. They are initially unknown. A capture-group key or receiver canvas alone is insufficient evidence of actual encoded dimensions.

Add a concurrency-safe accessor and internal publication operation.

```go
func (s *MirrorSession) EncodedVideoSize() (VideoSize, bool)
func (s *MirrorSession) recordEncodedVideoSize(width, height int) error
```

Use a dedicated mutex or one atomic immutable pair so status cannot read a torn width/height. Publish only dimensions established by the encoder output's H.264 SPS or the HEVC encoded-format/SPS path. Where a codec uses negotiated encoder output caps, those caps must describe the output actually being streamed. Receiver metadata, portal source dimensions, and requested bounds cannot populate this accessor.

`recordEncodedVideoSize` validates both axes. For a capped session, oversized or unusable actual dimensions stop that session through `ErrResolutionUnsupported` before publishing the invalid pair or forwarding media using it. Keep the same check on any later encoded-format update. H.264 and HEVC paths must both participate. Readiness can wait while no encoded pair is known.

`StreamInfo` reports two different pairs. `EffectiveWidth` and `EffectiveHeight` use JSON names `effective_width` and `effective_height`. For a capped attempt they are the fitted capture-group key and may be published as soon as that key is selected, before encoder output exists. `VideoWidth` and `VideoHeight` use JSON names `video_width` and `video_height` and come only from actual encoded output evidence. The actual pair is omitted until SPS or equivalent encoded-format evidence exists. The design's requirement to wait for encoder publication applies only to the actual pair. Status must never place the fitted pair in `video_width/video_height`.

`EncodedVideoSize()` returns only the actual encoded pair. Add a concurrency-safe `EffectiveVideoSize()` accessor for the effective selected capture-group key. Do not merge these accessors or infer one from the other.

Group sharing preserves existing source-authority checks. Different fitted keys or codecs never share a group. Equal compatible keys may share. Detaching one member cannot close another member's sink, session, audio, capture, or failure record. An encoder-group failure affects only its members and publishes a separately correlated refusal for each capped member when it is a resolution failure.

### 7.4 Failed-start producer

On `ErrResolutionUnsupported`, retain the exact entry and copied `(target, attempt_id)` through ordinary failed-setup resource cleanup. Cancel and close the failed attempt's protocol session/client, sinks, preparation, unused group, audio work, and registered workers using existing ownership checks. Never detach a later `d.streams[target]` entry by target text alone.

Use a mutex-protected retiring-attempt state while cleanup is pending. When cleanup finishes, one critical section removes the exact retiring ownership and publishes its `resolution_failures` entry. Status cannot observe a published resolution failure while its cleanup remains incomplete. Repeated status reads leave the failure visible. Do not rely on `lastError` or the aggregate `state` to deliver this failure.

Other setup errors keep existing diagnostics. Unknown immediate request errors never create asynchronous failures. Do not add `resolution_invalid` to any asynchronous schema.

## 8. Attempt-aware disconnect, acknowledgement, and idempotency

### 8.1 Wire and typed reply

Keep target-only disconnect's current response decoder for auto. Add this typed reply to `backend.contract` and `BackendReply`.

```python
DisconnectOutcome = Literal[
    "active_stopped", "failure_acknowledged", "already_retired", "attempt_mismatch",
]

@dataclass(frozen=True, kw_only=True)
class DisconnectReply:
    target: str
    attempt_id: str
    outcome: DisconnectOutcome
```

Add these Go wire types and fields alongside the Python reply. `DisconnectOutcome` has only the four literal values above, with constants `DisconnectActiveStopped`, `DisconnectFailureAcknowledged`, `DisconnectAlreadyRetired`, and `DisconnectAttemptMismatch`.

```go
type DisconnectOutcome string

// Additional daemon.Response fields.
Target string `json:"target,omitempty"`
AttemptID string `json:"attempt_id,omitempty"`
DisconnectOutcome DisconnectOutcome `json:"disconnect_outcome,omitempty"`
Code string `json:"code,omitempty"`
```

`Code` is the fixed new-surface error classification specified in sections 6 and 8. It is omitted from successful completion responses. Do not conflate `Response.Target` with the existing legacy `DeviceIP` aggregate.

Add `decode_disconnect(value: object, *, target: str, attempt_id: str) -> DisconnectReply | Err`. The raw response uses `disconnect_outcome` for `outcome`. Validate exact target and requested attempt text, the closed outcome set, exact `ok` type/value, and the existing control process exit rules. New response identifiers are required and cannot be recovered from an aggregate or the current actor operation.

The successful active-stop envelope is

```json
{"ok":true,"state":"idle","has_audio":false,"audio_muted":false,"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","disconnect_outcome":"active_stopped"}
```

The detached-failure acknowledgement envelope is

```json
{"ok":true,"state":"idle","has_audio":false,"audio_muted":false,"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","disconnect_outcome":"failure_acknowledged"}
```

A retry for A may return this envelope while B is streaming at the same target.

```json
{"ok":true,"state":"streaming","has_audio":false,"audio_muted":false,"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","disconnect_outcome":"already_retired"}
```

An unknown or mismatched request returns

```json
{"ok":false,"state":"streaming","has_audio":false,"audio_muted":false,"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000099","disconnect_outcome":"attempt_mismatch"}
```

The aggregate state and audio fields describe the daemon snapshot and may reflect other streams. They do not identify the cleaned attempt. The `target` and `attempt_id` members always echo the requested pair. Successful outcomes require ctl exit 0 and `ok=true`. `attempt_mismatch` requires `ok=false` and ctl exit 1. Reject contradictory combinations, missing identifiers, wrong IDs, nulls, unknown outcomes, duplicate identifier/outcome members, or a successful envelope with nonzero exit.

The adapter handles fixed `code=invalid_input` and `code=cleanup_timeout` negative envelopes before completion decoding. Otherwise it decodes attempt-aware disconnect before the generic negative-response and `_parse_ack` branches. `decode_disconnect` can represent all four outcomes. `PublishedDoubletakeControl.request` returns `Ok(DisconnectReply)` only for the three successful outcomes and maps an exact `attempt_mismatch` to `Err(cleanup_timeout)`. Malformed replies map to `dependency_incompatible` at this boundary. Transport cleanup converts every unproved result to `cleanup_timeout` and retains the obligation. Never interpret a generic `AckReply`, negative target-only acknowledgement, or empty target row set as an exact capped completion.

The actual process-response path is `_response_object`, which receives raw `CommandOutput.stdout` and applies `json.loads(..., object_pairs_hook=reject_duplicates)` before returning any dictionary. The hook rejects duplicate keys recursively in every JSON object. Feed its result into `decode_status`, `decode_disconnect`, and all new response decoders. Adapter tests must pass raw stdout containing duplicate top-level disconnect `target`, `attempt_id`, and `disconnect_outcome`; duplicate status `resolution_failures`; and duplicate `attempt_id`, `effective_width`, and `video_height` members inside a `streams[0]` object. Also include a duplicate member inside a `resolution_failures[0]` object. Assert sanitized incompatibility through the real process-output path. Direct decoder tests against already-built dictionaries are supplementary only.

### 8.2 Server state and lookup order

Use a key equivalent to this private Go type.

```go
type resolutionAttemptKey struct {
    target string
    attemptID string
}
```

Use the following explicit evidence record and daemon-owned maps. Additional synchronization fields may support the joins below, while these keys and retained meanings are required.

```go
type resolutionCompletion struct {
    priorOutcome DisconnectOutcome
    completedAt time.Time
}

// Additional daemon.Daemon fields, all protected by d.mu.
resolutionFailures map[resolutionAttemptKey]ResolutionFailure
resolutionCompleted map[resolutionAttemptKey]resolutionCompletion
```

`priorOutcome` is `active_stopped` or `failure_acknowledged`. `already_retired` is computed from a successful lookup in `resolutionCompleted`. Construct both maps empty for each new daemon instance. Do not populate completed evidence from an unknown ID, a status-read absence, a timeout, or admission alone.

Under `d.mu`, retain active snapshots, retiring/completing owners, visible resolution failures, and completed-attempt evidence keyed by this pair. Completed evidence must record that this daemon admitted the exact attempt and finished release. A lookup miss cannot establish completion. Internal cleanup completion and acknowledged retirement are separate states. For a resolution failure, closing the cleanup-complete channel does not itself create retired evidence or remove the published failure. That entry remains visible until its acknowledgement is applied. If an acknowledgement joins cleanup already in progress, it must re-enter the state machine after the join and atomically acknowledge the newly published failure before returning success.

Each registered capped stream has a completion channel created before publication. The completion owner closes it only after the connect worker can no longer allocate/publish resources and all resources owned by that attempt have settled. Any blocking cleanup or channel wait happens outside `d.mu`, `captureStartMu`, and `capturePortalMu`. Register worker counts before publication and before `Shutdown` can begin its wait. Avoid making a worker join itself. The last worker marks completion through its outer finalization after its own resource-release work.

For `resolution_failure_ack=true`, evaluate the following cases in order under the mutex.

| Existing exact-pair state | Required action and outcome |
| --- | --- |
| Completed evidence exists | Return `already_retired` without inspecting or mutating a newer active stream. |
| Exact completion is already in progress | Join that completion outside locks. After it settles, return an exact successful outcome or `already_retired`. No second target-only detach is permitted. |
| Matching active or retiring A still owns resources | Reserve one exact release owner, detach/cancel only A, finish/join its resources, store completion evidence, retire any A failure, then return `active_stopped`. |
| A's published failure exists after internal cleanup | Atomically remove only that failure, store completion evidence, and return `failure_acknowledged`. B may remain active. |
| No admitted exact pair is known | Return `attempt_mismatch` with no mutation, including when the target currently has B or has no stream. |

An ID-only raw disconnect can release a matching active attempt. It refuses a detached failure until `resolution_failure_ack=true` is supplied. Application capped cleanup always uses the true form, making ordinary Stop and failed-start acknowledgement share the same exact release authority.

A completed natural or non-resolution-error termination of a capped attempt also stores exact completion evidence after cleanup. This allows a later exact Stop to return `already_retired`. Attempt reuse is refused for the rest of that daemon lifetime. A legacy target-wide disconnect remains available to historical ctl clients and must retain its existing meaning. If it releases a capped stream, it also records completion for that admitted attempt after cleanup. The application never uses this legacy operation to settle a capped obligation.

If cleanup is still pending when a client times out or disconnects, retain its in-progress owner. Do not create completion evidence or return success early. The daemon may finish cleanup after the client has gone. Subsequent requests join or observe that same completion. `resolutionDisconnectTimeout = 4.0 * time.Second` is the daemon handler's total join/observation budget. The application `CONTROL_TIMEOUT = 5.0` seconds leaves one second for process startup, socket transit, response decoding, and final authority revalidation. The daemon handler must return before its four-second budget, while the client remains bounded by five seconds. A process-boundary test delays dispatch and drives the handler to its deadline, asserting the fixed cleanup-timeout envelope or the exact successful outcome and retaining the original pair for retry.

A handler timeout response has this shape.

```json
{"ok":false,"state":"connecting","has_audio":false,"audio_muted":false,"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","code":"cleanup_timeout","error":"cleanup_timeout"}
```

The response has no `disconnect_outcome`. It is a negative timeout classification, not a successful completion receipt.

### 8.3 M5-01 lost-reply rule

Distinguish these two cases explicitly.

- An acknowledgement never applied leaves the visible failure entry unchanged.
- An acknowledgement applied under the mutex retires that failure and records completed-attempt evidence before encoding or writing its reply. Losing the reply does not undo either change.

Keep completed-attempt evidence for the lifetime of the exact daemon instance, without TTL eviction or replacement when a newer attempt starts at the target. It contains no credential and requires no new durable application schema. A request for A must look up A's completed evidence before comparing the active target entry with B.

The transport retains A's local obligation until it receives an exact successful A response and completes authority revalidation. Its subsequent identical request may obtain `already_retired`. That response settles A even while status contains B. Unknown token C returns `attempt_mismatch` and cannot inherit A's evidence. Using A at a different target also cannot inherit it.

A new daemon instance has a separate evidence namespace. Never replay A against a replacement daemon and accept its empty status as retirement. Existing receipt-backed proof of exact old-daemon termination and resource release is the separate recovery authority for that case. An unproved old-daemon termination preserves the obligation and existing recovery fence.

## 9. Status envelopes and Python decoding

### 9.1 Producer envelope

Extend `StreamInfo` with `AttemptID string`, `EffectiveWidth int`, `EffectiveHeight int`, `VideoWidth int`, and `VideoHeight int`, using `attempt_id,omitempty`, `effective_width,omitempty`, `effective_height,omitempty`, `video_width,omitempty`, and `video_height,omitempty`. Every state row for a capped attempt carries its exact attempt ID, including `connecting`, `pin_required`, and `streaming`. The effective pair is reported once the fitted capture-group key is selected. The actual pair is reported only when encoded output evidence exists. Auto rows may omit all new members.

Add this failure type and `Response.ResolutionFailures` with tag `resolution_failures,omitempty`.

```go
type ResolutionFailure struct {
    Target string `json:"target"`
    AttemptID string `json:"attempt_id"`
    Code string `json:"code"`
}
```

The failure code is exactly `resolution_unsupported`. Sort stream rows by the existing `DeviceIP` ordering. Sort failures by target, then attempt ID for deterministic serialization. Publishing or acknowledging a failure never changes another stream's projected state or audio fields.

A complete streaming status example is

```json
{"ok":true,"state":"streaming","device":"TV","device_ip":"192.0.2.10","has_audio":false,"audio_muted":false,"streams":[{"device":"TV","device_ip":"192.0.2.10","state":"streaming","has_audio":false,"audio_muted":false,"volume_state":"unrequested","audio_closed":true,"attempt_id":"00000000-0000-4000-8000-000000000001","effective_width":1000,"effective_height":562,"video_width":996,"video_height":560,"source":{"type":1,"width":1920,"height":1080,"x":0,"y":0,"has_position":true}}]}
```

Encoded size, effective capture bound, and source geometry intentionally differ in that example. The source describes the captured monitor. The effective pair describes the fitted capture-group key. The video pair describes actual encoded output and may be smaller than its effective bound. It must never be replaced by the effective pair when actual evidence is absent.

A detached failure with no active streams is

```json
{"ok":true,"state":"idle","has_audio":false,"audio_muted":false,"resolution_failures":[{"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","code":"resolution_unsupported"}]}
```

The same failure can coexist with B streaming or another target waiting for credentials. Preserve `statusResponseLocked`'s existing aggregate rules. The first streaming row supplies aggregate audio, and the first waiting row overrides aggregate device/target and credential fields. A failure record never creates a synthetic `pin_required` or `streaming` aggregate.

### 9.2 Typed Python additions

Add to `BackendStream`

```python
attempt_id: str | None = None
effective_size: Size | None = None
video_size: Size | None = None
```

`effective_size` decodes only the optional `effective_width/effective_height` pair and describes the fitted capture-group key. `video_size` decodes only the optional `video_width/video_height` pair and describes actual encoded output. Both are optional `Size` values, but they have distinct evidence authority. A malformed optional effective pair normalizes to `None` and does not poison another target's valid row. A malformed or missing actual pair also becomes `None` and can never satisfy capped readiness.

Add the frozen keyword-only type and the defaulted `StatusReply` field

```python
@dataclass(frozen=True, kw_only=True)
class ResolutionFailure:
    target: str
    attempt_id: str
    code: Literal["resolution_unsupported"]

resolution_failures: tuple[ResolutionFailure, ...] = ()
```

Decode `effective_width/effective_height` and `video_width/video_height` independently into two `Size` values. Each pair requires both exact integers, even, positive, and within 16384. If either member of a pair is missing or invalid, including null, normalize that whole pair to `None`. Do not reject a different target's valid stream solely for malformed optional size telemetry. Do not accept one axis from an earlier response or infer either pair from `source`. The effective pair is never actual telemetry. The actual pair is the only pair used for readiness and `StreamHandle.video_size`.

An absent attempt ID becomes `None`. A present invalid attempt token also yields `None` for readiness correlation and can never certify capped readiness. Do not coerce it to a string. A valid but wrong token remains distinct so the transport can detect stale-attempt evidence. The `BackendStream` constructor validates a present `video_size` as an exact even `Size`. `ResolutionFailure` validates its exact field types, attempt grammar, and closed code in `__post_init__`. `StatusReply` requires an exact tuple of typed failure entries, following its existing stream-tuple validation convention.

Omitted `resolution_failures` becomes `()`. A present value must be a list. Each entry must be an exact object containing exactly `target`, `attempt_id`, and `code`, all with exact validated string types and the closed code. Reject null, extra/missing members, malformed tokens, unknown codes, and duplicate `(target,attempt_id)` entries with sanitized `Err(dependency_incompatible)`. The actual process-response boundary must parse JSON with a duplicate-rejecting `object_pairs_hook` before `_response_object` converts it to a dictionary. A duplicate anywhere in a security-relevant response, including `target`, `attempt_id`, `disconnect_outcome`, `resolution_failures`, `video_width`, or `video_height`, is rejected before status or disconnect decoding. Direct decoder tests against dictionaries are supplementary only. Preserve the existing strict handling of required stream fields, credentials, audio/volume fields, source geometry, ownership metadata, and aggregate consistency.

A valid failure for another attempt or target is data for that owner and has no effect on the current start. An invalid full response is a protocol read failure under the existing bounded status-failure policy. Never expose raw backend `error` text, arbitrary failure keys, or credential data in the typed reply.

Update fixtures and any helper that reconstructs `statusResponseLocked` so tests still obey actual aggregate projection, ordering, and serializer omission rules. Feed actual Go producer envelopes into `decode_status` for acceptance coverage.

## 10. Transport readiness and attempt ownership

### 10.1 Private stream state

Store these fields on `_Stream` in addition to its existing ownership and cancellation fields.

```python
mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()
attempt_id: str | None = None
readiness_observation: BackendStream | None = None
verification_deadline: float | None = None
resolution_error: Diagnostic | None = None
```

Set the immutable policy and optional `attempt_id` when allocating the stream. A capped stream sets `attempt_id=str(stream.context.operation_id)` once. Auto stores `None`, including on a resolution-capable profile. Credential submission, status reads, stop contexts, and marker generations never replace it. `readiness_observation` retains only the final current row accepted by the readiness owner. `verification_deadline` is set once for the verification phase. `resolution_error` retains the terminal fixed diagnostic while cleanup is uncertain.

Retain exact target, original context, daemon identity/proof, lease, current handle, source observation, terminal resolution result, and cleanup state until release is proved. The final handle's `start_operation_id` remains that same original UUID. Do not use the credential submission ID, a status-read ID, or a Stop operation ID as the backend attempt ID.

`_observe_credential_request` snapshots `RelayStartOptions.mirror_video_policy` and `attempt_id` directly from this `_Stream`. `submit_credential` requires those two values to equal the retained stream values before dispatch. It builds `CredentialPayload.max_resolution` from the snapshotted policy's `max_size` and copies the snapshotted attempt unchanged. This forwarding is independent of `target_volume_proven`, which continues to gate only audio/volume option forwarding. Auto snapshots and retries omit both resolution members. A mismatched snapshot is `stale_event` with no credential process call.

Capability refusal happens before allocating `_Stream` or dispatching connect. After allocation, every failure path that may have reached the daemon owns exact cleanup. A new immediate `invalid_input` rejection is provably unallocated by section 6 and may drop local allocation after the exact complete reply. Unknown outcome always goes through cleanup.

### 10.2 Exact observation selection

Use a shared private pure selector for the readiness waiter, source verification, credential prompt observation, and resolution-refusal handling. For a capped attempt, the selector receives `(status, stream.target.canonical_host, stream.attempt_id)` and returns only a typed selection result containing the exact matching rows and failures. It performs no size/source verification, cleanup, acknowledgement, actor mutation, or diagnostic publication.

The original acquisition's transport readiness owner is the sole owner of encoded-size/source verification and the sole sender of a resolution-failure acknowledgement. The credential observer records only its exact raw streaming observation for marker settlement and the readiness join. It never treats missing size as a credential failure, starts a second verifier, or acknowledges a backend failure. The actor learns of transport refusal through the owner-correlated transport failure/ready result and marks `resolution_refused` before queued credential completions can render success. No second cleanup path is created.

The pure selector applies these decisions in order, after the post-await freshness checks. Its callers interpret the result under their own ownership rules.

1. Select `resolution_failures` with the exact target and attempt. A matching entry is returned as typed refusal evidence. Only the original acquisition's readiness owner maps it to `unsupported_mode` and sends exact acknowledgement cleanup. Other entries are ignored.
2. Select stream rows matching both target and attempt. More than one exact match is returned as duplicate evidence. Only the readiness owner refuses with `unsupported_mode`. Unrelated rows cannot hide this duplication.
3. One exact row is eligible for caller-specific state and size validation. Extra rows for different targets or old attempts do not override a valid current row.
4. With no exact row, foreign-target rows are progress only. A same-target row carrying a different valid attempt ID is stale-attempt evidence and is returned to the owner. A same-target row lacking usable attempt identity cannot establish readiness and waits within the same deadline.
5. A selected `pin_required` row may create only its own credential request. A selected `connecting` row remains progress. A selected `streaming` row is accepted by the readiness owner only with valid in-bounds size and successful existing source verification.

Auto keeps its existing target-only row behavior, with optional valid telemetry copied when a current streaming row is available. Auto never consumes a capped attempt's failure record. The feature must not start new resolution polling for a legacy auto path that previously needed none.

For a selected capped streaming row, missing/malformed size waits within the existing post-stream verification budget. A valid pair exceeding either maximum refuses immediately. A valid smaller pair succeeds. Duplicate exact rows and stale-attempt evidence never succeed from aggregate status. Do not convert a foreign target's malformed optional size, oversize, credential row, or failure record into the requested target's refusal. Expiry without a usable exact-attempt streaming row is `unsupported_mode` for a capped attempt, subject to the concrete source, protocol, identity, and cleanup precedence in section 12.

### 10.3 Readiness handoff and final handle

Preserve the entry-point signature of `start_stream` in section 3.2 and the external `TransportEvent` schema. The ready event already contains `stream`, and that finalized handle carries `video_size`. Keep `SourceVerificationPayload` for its existing physical-source evidence.

Refactor private readiness helpers so the verified final `BackendStream` observation reaches `_claim_streaming_readiness`. One concrete required handoff is

```python
async def _await_connecting_stream(self, stream: _Stream) -> Result[BackendStream]
async def _claim_streaming_readiness(
    self, stream: _Stream, observation: BackendStream | None = None,
) -> Err | None
```

The optional observation supports existing auto paths. Capped paths must supply the exact selected observation. Source verification may consume subsequent current status rows within the same absolute verification deadline. If it does so, the final selected row must again satisfy attempt, streaming-state, source, and size checks, and that final row supplies `video_size`. Never combine one row's dimensions with another attempt's source proof.

Before and after each status await, source-verification await, and ownership await, check the target registry, endpoint fingerprint/generation, exact daemon object and instance/proof, original operation/session/trust generations, lease owner, cancellation, abandonment, and readiness handoff flags. A stale completion cannot finalize or publish a handle. Existing stale/ownership diagnostics retain precedence when their authority is what failed.

Finalize `stream.handle` with source connector and `video_size` once all evidence is accepted, before setting `ready=True`, emitting ready, or returning acquisition success. Ready and `Ok(StreamHandle)` must contain the identical finalized value. No ready event may contain a provisional handle later changed by `replace`. After publication or pending-start handoff, do not mutate any equality field of that handle. Later telemetry is not an equality update.

For capped failure cleanup, retain the provisional exact handle if one exists. It may have `video_size=None`. It remains cleanup authority and cannot be promoted to ready by a late status result.

### 10.4 Asynchronous refusal and cleanup

Consume a matching `ResolutionFailure` only by sending `DisconnectPayload(attempt_id=stream.attempt_id, resolution_failure_ack=True)` to the same authenticated daemon and original target. Consume means beginning acknowledgement, with the local obligation retained until the exact successful response and authority confirmation arrive.

`_stop_owned` branches on whether the retained stream is capped. All capped paths use that payload, including ordinary Stop, Cancel, abandonment, local readiness timeout, source refusal after a capped connect, resolution refusal, credential failures, endpoint retirement, and daemon recovery while the old daemon is still controllable. Use `str(stream.handle.start_operation_id)` or the retained original context and assert equality with `stream.attempt_id`.

Capped cleanup accepts only `active_stopped`, `failure_acknowledged`, or `already_retired` for that exact pair. It does not require target-wide absence and does not allow the legacy `verify_target_absence=False` fast path to accept a generic acknowledgement. A valid B row can remain at the target.

Keep `_streams`, retained handles, release tracking, and actor cleanup ownership until exact completion. Any timeout, wrong response ID, `attempt_mismatch`, malformed reply, socket/daemon mismatch, or failed final authority check returns `cleanup_timeout`. A subsequent `RetryCleanup` resends the same original pair. It never reconstructs an ID from the latest command context and never falls back to target-only disconnect.

Preserve `TargetRegistry.require_cleanup` address-ownership restrictions. Attempt IDs do not relax an address replacement fence. For same-receiver endpoint migration, clean the retained old target when existing cleanup authority still proves it. If another receiver has replaced that address, do no unsafe control I/O and retain the obligation for existing exact-daemon release/reconciliation. A new attempt or replacement daemon cannot receive an old target's cleanup merely because it uses the same address.

Existing pending-Start Stop handoff stays non-blocking with respect to the Start's read-only readiness wait. Signal `readiness_stop`, cancel only its owned status/source read, release the stream lock, and transfer the exact handle once. Join any dispatched credential command and its owner-correlated settlement according to the existing marker contract. Stop does not cancel or duplicate that command.

After successful failure acknowledgement, return the original `unsupported_mode` refusal. If cleanup is uncertain, return `cleanup_timeout` instead and retain the original diagnostic privately for eventual terminal projection. Resolution failure cleanup cannot erase a credential recovery marker whose separate settlement remains uncertain.

## 11. Actor state, credential reports, and UI

### 11.1 Actor transitions

Both standalone Mirror and composed reconnect success paths copy `handle.video_size` into `mirror_video_size`, including overwriting an old value with `None` for current auto evidence. Virtual success never copies `video_size` into any Mirror or Virtual resolution field.

| Event | Required actor behavior |
| --- | --- |
| New Mirror start admitted or fresh transport lease | Clear `mirror_video_size`, retain instance policy in dependencies, enter existing Connecting/start stage. |
| Valid current Mirror acquisition and ready handoff | Store exact handle, copy `video_size`, enter existing Streaming/active projection. |
| Network loss, endpoint retirement, or daemon recovery begins | Clear current Mirror size as the old lease loses active authority. Retain source/output according to existing reconnect rules. |
| Auto reconnect succeeds without telemetry | Store `mirror_video_size=None`. Historical size must disappear. |
| Stop, Cancel, failure, or confirmed mode switch begins | Clear current Mirror telemetry while retaining any exact cleanup handle. |
| Virtual start/success/reconfiguration | Keep Mirror telemetry absent. Existing `resolution`, `observed_resolution`, and `accepted_resolution` retain Virtual meanings. |
| Current resolution refusal after exact cleanup | `transport=Failed`, `next_retry_at=None`, `last_error=unsupported_mode`, no automatic attempt. |
| Exact cleanup unconfirmed | Keep cleanup ownership and `cleanup_pending=True`, expose `cleanup_timeout`, block new acquisition. |

`ReconnectLifecycle._connection_failed` and its failed-event path must treat `unsupported_mode` as terminal and `cleanup_timeout` as a cleanup barrier. Preserve `intent_active` for composed terminal failure so existing explicit Retry/Stop actions remain meaningful. Standalone initial-start cleanup may clear intent through its existing ordered transaction. In both cases the unchanged failed intent creates no timer, daemon restart, reconnect attempt, or video-only retry. An explicit user Retry may attempt the same configured policy again after cleanup is settled. A policy change requires a new application invocation.

Do not map `resolution_unsupported` to generic `transport_failed` or `unsupported_source`, since those paths can enter a different retry policy. Source-verification failures remain `unsupported_source`. Never bypass source refusal because the encoded dimensions fit.

### 11.2 Credential observation joins readiness

Keep `TransportPort.read_credential_status(target, context) -> Result[StatusReply]` unchanged. It returns an owner-correlated decoded snapshot and performs no readiness publication. Resolution checks belong to the original acquisition's transport readiness owner. The credential observer must not run a competing size verifier or send a competing failure acknowledgement.

Extend `_CredentialRun` with the following transient fields.

```python
streaming_observed_at: float | None = None
verified_ready: StreamHandle | None = None
resolution_refused: bool = False
```

Add `SessionContext._mirror_ready_by_lease: dict[LeaseId, StreamHandle]`, initialized empty, to retain admitted Mirror ready evidence that arrives before acquisition-effect or credential-settlement delivery. Entries are scoped to the current actor generation and removed when their lease is retired, stopped, or superseded. Add the synchronous actor helper

```python
def _maybe_report_credential_connected(
    self, ctx: SessionContext, submission_id: OperationId,
) -> None
```

Call that helper after raw credential status observation, durable marker transition/retirement completion, ready-event admission, and acquisition adoption. It may set `connected` for a capped request only when all of these conditions hold together.

- The run has a complete `Submitted` reply and a recorded exact raw streaming observation within its original report deadline.
- The existing required marker retirement transition succeeded and `run.retired` is true.
- The settlement is current, reporting is unsuppressed, and `resolution_refused` is false.
- Admitted ready evidence exists for the settlement owner's lease, and `ctx.state.stream` equals that finalized handle after acquisition adoption.
- Receiver, target, original Start ID, daemon instance, endpoint/session/trust generations, and lease match the captured owner and current actor state.

The helper copies the admitted handle into `run.verified_ready` and does not perform I/O. Mark exact-owner runs `resolution_refused=True` before processing late marker/report completions for a resolution refusal. Clear their pending success evidence. Auto retains its existing credential reporting contract.

A credential submission's operation ID remains its settlement ID and never becomes the stream attempt ID.

For capped observation, filter rows and failures by the request's snapshotted attempt ID. Apply the following behavior.

| Observation or event | Credential marker and visible report |
| --- | --- |
| Complete credential reply without streaming | Continue the existing bounded observation and marker-settlement path. |
| Exact raw streaming row, missing or malformed size | May record raw target observation for marker retirement. Keep visible report pending until verified ready. |
| Exact raw streaming row with valid smaller size, but ready event not yet admitted | Same pending report. The observer cannot self-authorize `connected`. |
| Matching verified ready event arrives before raw streaming observation | Retain exact ready evidence until the observation/settlement join completes. No premature report. |
| Exact raw streaming observation and matching verified-ready handle both admitted | Permit `connected` after existing durable marker transition requirements. |
| Oversize, matching failure entry, or transport resolution refusal | Suppress a pending success and clear/replace an already queued success before rendering. Continue separate marker and exact cleanup settlement. |
| Missing/foreign/stale row or superseded owner | Never borrow another attempt's ready event. Preserve existing absence/deadline/stale handling. |
| No complete command reply | Keep `outcome_unknown` and its existing durable recovery fence. A size observation cannot convert it to known success. |

A durable `TerminalReplyRetirement(target_observation="streaming")` continues to describe raw observation of a command outcome. It must not independently choose `report="connected"` for a capped request. Change the current `credential_transition`/`credential_retire` reporting branch accordingly. Marker retirement and release fencing remain separate authorities from readiness and rendering.

Keep a pending raw-streaming observation after marker retirement if needed until the original acquisition settles or its original report deadline expires. This is transient actor state and creates no new polling owner. Ready-event admission or acquisition completion re-evaluates the join synchronously through actor dispatch. Do not wait for another status tick to expose a ready result that is already admitted.

The ready event may arrive inside `start_stream` before its effect result. Preserve the composed lifecycle's `pending_ready` bridge and require the acquired finalized handle to equal the ready handle before using either for the report. Standalone Mirror must also retain or admit the corresponding ready evidence. A late ready event after refusal, cancellation, cleanup handoff, endpoint replacement, or a newer lease is discarded.

When the observation deadline expires without verified ready, use `not_observed_streaming` for a complete reply and `outcome_unknown` for an uncertain reply. Never reopen the credential editor automatically. A resolution refusal may leave no prompt while its fixed diagnostic is shown. Existing dismissal and Stop suppression rules continue to prevent stale reports.

### 11.3 UI projection

Add to frozen `PaneState`

```python
mirror_video_size: Size | None = None
mirror_video_size_readout: str = "Unknown"
```

`project` copies the transient field only for the current Mirror projection. Format a known pair as `WIDTH × HEIGHT`, using the existing size formatter where suitable. Add a read-only `QLabel` with object name `mirrorVideoSizeLabel` and accessible name `Encoded Mirror size`, with a separate static label `Encoded Mirror size`. Its value is `Unknown` when absent. Show the row in Mirror mode, including Connecting and failed/cleanup states, and clear it on no selection. Hide it in Virtual mode.

The presenter passes the resulting pane without recomputing dimensions. Rendering the label emits no command, preference write, resolution selection, or start action. Keep the existing Virtual picker candidate collection, `_selected_size`, `_row_size_label`, `set_resolutions`, `choose_resolution`, and `ChangeResolution` behavior independent. The dense receiver-list output-size column retains its current Virtual meaning.

The capped credential notice `Connected to <title>.` requires the actor's verified report. A queued stale report must not override a current `unsupported_mode` or `cleanup_timeout` diagnostic. Preserve existing diagnostic/action precedence for trust cleanup, owned-resource cleanup, retained Virtual outputs, and credential recovery.

## 12. Durable compatibility, cleanup, and time bounds

### 12.1 Durable records

Keep session document schema `airplay-linux/session`, version 1, and `_SESSION_FIELDS` unchanged. Neither `mirror_video_size` nor the launch policy is written, even as null. Keep receiver preference and ownership schemas unchanged. Exclude both from diagnostic/export allowlists unless a separate explicit permitted transient projection is introduced and tested. No credential or maximum preference is added to recovery markers.

Keep `_STREAM_FIELDS`' durable representation unchanged. `StreamHandle.video_size` is excluded from `_dump_stream`, and `_load_stream` supplies `None`. Continue accepting both existing nested stream shapes, with and without `source_connector`. Reject unrecognized durable fields as before. Adding `video_size` to in-memory handle equality must not silently add it to storage's explicit allowlist.

`_safe_snapshot` explicitly clears `mirror_video_size` before custom stores can observe the snapshot, in addition to clearing stream/lease, credentials, challenge, and other transient fields. `decode_session` and startup recovery always produce `mirror_video_size=None`. A persisted old active session cannot certify a current encoded canvas or reconstruct an old capped policy. New invocation config controls subsequent starts after existing recovery has proved release.

Round-tripping a prior canonical session document keeps the same field inventory and canonical bytes. `observed_resolution`, remembered Virtual `ResolutionDecision`, queued starts, and receiver remembered resolution retain their prior meaning. A session containing transient Mirror telemetry encodes identically to the same session with that telemetry absent. A direct legacy `StreamHandle` document decodes with `video_size=None`.

Completed-attempt evidence is server memory scoped to one daemon instance. It is not a new trust record. Existing credential recovery markers and launch receipts remain the durable authorities after application interruption. On restart, reconcile the old daemon using those authorities before a new invocation's policy can acquire a stream.

### 12.2 Existing budgets and required application

| Budget | Existing value | Resolution requirement |
| --- | --- | --- |
| `CONTROL_TIMEOUT` | 5.0 seconds | Each connect/disconnect/credential command remains bounded. New exact acknowledgements do not extend it. One second is reserved for process startup, socket transit, decoding, and final authority revalidation after the daemon's 4.0-second handler budget. |
| `CONNECT_STREAMING_TIMEOUT` | 20.0 seconds | Existing accepted-target/handshake observation and credential report windows remain. Foreign rows and malformed evidence do not restart them. |
| `PERMISSION_WAIT_TIMEOUT` | 300.0 seconds | Interactive capture wait remains cancellable. Credential editing uses its existing exact pause accounting. |
| `SOURCE_TIMEOUT` | 5.0 seconds | Share one absolute post-stream source/encoded-size verification deadline. Missing size and source do not each get a new five seconds. |
| `SOURCE_POLL_INTERVAL` | 0.1 seconds | Reuse the current polling scheduler. No resolution background poller is added. |
| `STATUS_FAILURE_BUDGET` | 3 consecutive failures | Preserve existing bounded protocol-read failure behavior. A valid resolution refusal is a terminal observation. |
| Transport/application shutdown | 15.0 seconds | Retain existing overall deadline, exact release evidence, and escalation. |
| Daemon attempt-disconnect wait | 4.0 seconds | One total join/observation budget. The five-second application `CONTROL_TIMEOUT` leaves one second for process startup, socket transit, decode, and authority revalidation. Expiry preserves the owner and returns the fixed `cleanup_timeout` negative envelope without `disconnect_outcome` or completion evidence. |
| Daemon socket request deadline | 30 seconds | Preserve the producer's current socket I/O bound independently of the handler wait. |

For capped readiness, start the shared `SOURCE_TIMEOUT` deadline when the first exact streaming row is observed. Until then retain the existing accepted, permission, and handshake phases. Once streaming verification starts, source or size absence, a return to connecting, or an empty/foreign-only response cannot reset that deadline. Enforce both monotonic-clock and actual await bounds. A status call cannot add a fresh full control timeout after only a fraction of the verification budget remains. Success arriving at or after the applicable absolute deadline is refused.

Preserve pause accounting while a live matching credential request is being edited. Resume on submission attempt, prompt end, or dismissal. Only the existing human-input wait is suspended. Capped size verification and credential outcome observation are bounded after their owning phase starts. Stop overrides a suspended readiness wait through the existing handoff signal and never waits for typing time to expire.

Missing or malformed capped dimensions at deadline produce `unsupported_mode` after exact cleanup. Source verification's own concrete refusal retains its existing source diagnostic. Identity invalidation retains stale/ownership behavior. Any unconfirmed cleanup overrides a resolution diagnostic with `cleanup_timeout`.

A transport cleanup timeout retains local stream ownership even if the daemon may later finish. Retrying uses the same pair and can observe `already_retired`. A caller timeout never means the worker has stopped, the failure has been acknowledged, or a credential marker has retired. Existing exact old-daemon termination proof supplies the recovery authority. Sending an old attempt to a new daemon cannot establish release.

## 13. Required regression inventory

The following named tests are implementation acceptance requirements. Parameterization may supply the listed cases. Existing tests remain in place unless an assertion explicitly changes under this contract. A test must assert behavior across its actual boundary, including no-I/O assertions for admission refusals. Names below identify new tests to add to the stated files.

### 13.1 Domain, application, and composition

| File and test | Required assertions |
| --- | --- |
| `tests/domain/test_contracts.py::test_mirror_video_policy_is_frozen_auto_by_default` | Equality, hashability, frozen fields, `None` default, no mutable nested option state. |
| `tests/domain/test_contracts.py::test_mirror_video_policy_requires_even_bounded_size` | Exact types, booleans, odd axes, both range edges, `2x2`, `16384x16384`, wrong objects. Generic odd `Size` remains available. |
| `tests/domain/test_contracts.py::test_mirror_video_evidence_types_validate_without_changing_virtual_types` | Handle/snapshot validation, default absence, unchanged `StartRequest` and Virtual resolution types. |
| `tests/app/test_composition.py::test_mirror_max_resolution_cli_parses_policy` | Omission, canonical input, leading zeros, argparse destination, `_roots` propagation, read-only parse behavior. |
| `tests/app/test_composition.py::test_mirror_max_resolution_cli_rejects_before_composition` | Full invalid grammar inventory from section 3, fixed message/status 2, 19-digit operand accepted for range/parity validation, 20-digit operand rejected before integer conversion, no runtime/guard/process calls. |
| `tests/app/test_composition.py::test_runtime_config_installs_mirror_policy_in_all_dependency_branches` | Production and injected dependencies, config wins over a different injected cap, default auto, same dependencies across manager/startup/persistence. |
| `tests/app/test_production_manager.py::test_composed_mirror_starts_keep_instance_video_policy` | Presenter, direct manager, queued switch, audio-decision continuation, selected-source and desktop starts reach actual recorded transport calls with identical policy. |
| `tests/app/test_runtime_regressions.py::test_mirror_video_policy_never_enters_start_request_or_preferences` | Presenter requests and saved receiver writes carry no override. A fake caller cannot inject per-receiver policy through `StartRequest`. |
| `tests/session/test_reconnect.py::test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts` | Network retry, endpoint change before notice, same-address generation change, daemon replacement, new operation/lease, unchanged policy. |
| `tests/session/test_virtual_and_resolution.py::test_virtual_acquisitions_always_use_auto_mirror_policy` | Initial, retry, reconfigure, queued switch, composed reconnect, daemon recovery. Preserve remembered resolution and owned-output verification. |
| `tests/testing/test_fakes.py::test_fake_transport_records_mirror_policy_and_optional_video_size` | Signature conformance, auto default, call record, scripted size, unchanged lease/stop behavior. |

Retain the existing composition route-collision and manager-identity tests. Adapt policy-specific expectations only where config intentionally replaces a differing injected value. Test standalone Mirror acquisition separately so a composed override cannot hide a missed call site.

### 13.2 Recognition, argv, and decoder boundaries

| File and test | Required assertions |
| --- | --- |
| `tests/backend/test_contract.py::test_target_resolution_third_table_and_token_matrix` | Every row of section 4.3, independent completeness, both accepted sender flag sets, no profile proliferation or private promotion. |
| `tests/backend/test_contract.py::test_target_resolution_requires_exact_rows_and_own_scope` | Each changed summary/signature, duplicate/missing/extra row, negation, borrowed scope, reordered options, unknown extra token on third table. |
| `tests/backend/test_contract.py::test_target_resolution_keeps_historical_profile_recognition` | Existing legacy/source/volume fixtures, target-resolution token alone on old tables, existing unrelated-token behavior, missing original token whole refusal. |
| `tests/backend/test_credential_relay.py::test_relay_recognizes_resolution_table_without_promoting_authority` | Third-table relay proof, exact connect summary, independent keyring/owned control and four false transaction flags. |
| `tests/backend/test_control.py::test_resolution_connect_and_disconnect_argv_are_exact` | All section 5 forms, absolute socket, target required, both audio modes, absent/zero/positive volume, cap independent of volume payload. |
| `tests/backend/test_control.py::test_resolution_options_refuse_before_any_io_without_capability` | No generic run, credential run, ownership/status probe, stream allocation, or connect/disconnect mutation for unsupported options. Auto remains unchanged. |
| `tests/backend/test_control.py::test_resolution_payloads_reject_invalid_types_and_correlations` | Exact size/policy/token/bool types, cap without ID, initial ID without cap, bad acknowledgement flag, Virtual misuse, secret/source restrictions. |
| `tests/backend/test_credential_relay.py::test_resolution_credential_argv_keeps_secret_last_and_redaction_exact` | Legacy, volume, cap-only, all-options, retain-snapshot form, final indices 9/13, whitespace secret, repr/journal/cancellation paths, wrong metadata no I/O. |
| `tests/backend/test_credential_relay.py::test_resolution_credential_refusal_keeps_dispatch_classification` | Locally invalid no-spawn, complete negative acknowledged, partial/lost timeout uncertain, post-reply authority failure, marker generation retained. |
| `tests/backend/test_contract.py::test_status_video_dimensions_decode_as_independent_optional_pairs` | Missing/both valid for each pair, every partial/malformed combination, bool/string/float/null/odd/range cases, no source substitution, effective never populates actual, other target remains usable. |
| `tests/backend/test_contract.py::test_status_attempt_and_resolution_failures_are_typed` | Omitted defaults, exact tokens, malformed token cannot certify, exact three failure fields, closed code, duplicate pair/member, invalid container and extra members, raw duplicate keys through `CommandOutput.stdout` rejected before dictionary decoding. |
| `tests/backend/test_contract.py::test_resolution_status_preserves_legacy_aggregate_projection` | Sorted mixed connecting/streaming/PIN/password rows, audio from first streaming, credential override from first waiting, failures independent, no new aggregate size authority. |
| `tests/backend/test_control.py::test_attempt_disconnect_requires_exact_completion_envelope` | All four outcomes, exit/ok consistency, wrong/missing target or ID, unknown/null outcome, duplicate members, generic ack refusal, safe fixed diagnostics. |
| `tests/backend/test_control.py::test_resolution_process_response_rejects_duplicate_members` | Raw process stdout with duplicate top-level disconnect fields, a duplicate status failure-list member, duplicate effective/actual dimension members inside `streams[0]`, and a duplicate field inside `resolution_failures[0]` is rejected before dictionary conversion. A unique canonical envelope decodes. |
| `tests/backend/test_control.py::test_resolution_disconnect_timeout_budget_is_nested` | Delayed dispatch plus daemon handler wait proves the four-second server budget, one-second client/process headroom, fixed `cleanup_timeout` negative response without a successful `disconnect_outcome`, exact original pair retention, and retryability. |
| `tests/backend/test_control.py::test_resolution_mutations_preserve_dispatch_and_daemon_authority_fences` | Missing fence before I/O, replacement during awaited ownership, unchanged predicate through wrappers, final authority failure, no public-token bypass. |

Retain `test_volume_unknown_tokens_grant_nothing_and_legacy_omission_stays_false`, `test_volume_surface_requires_no_new_profile_or_sender_flags`, current control mappings, and current relay redaction tests. Add third-table fixtures and keep old fixtures' original capability identities.

### 13.3 Transport readiness and concurrent targets

Add these tests to `tests/transport/test_doubletake.py`.

| Test | Required cases and assertions |
| --- | --- |
| `test_capped_start_retains_policy_and_original_attempt_in_connect` | Snapshot on exact lease, original UUID string, cap independent of audio and initial volume, unsupported feature no dispatch. |
| `test_capped_readiness_requires_current_attempt_and_encoded_size` | Connecting/streaming acknowledgement is progress, no aggregate success, missing ID, wrong ID, missing/malformed pair, eventually valid smaller pair, same final handle in event and result. |
| `test_capped_status_selection_is_target_local` | Valid A with another streaming target, foreign-only then A, foreign oversize/credential/failure alongside valid A, stale A row alongside current B, no foreign refusal. |
| `test_capped_duplicate_matching_rows_refuse_among_unrelated_streams` | Duplicate exact rows cause one terminal refusal and exact cleanup. A duplicate foreign row cannot create an A resolution decision. |
| `test_capped_oversize_and_stale_attempt_refuse_without_ready` | Either oversize axis, same-target wrong valid attempt, absence of usable current evidence, no ready/audio-success publication. |
| `test_capped_resolution_failure_is_consumed_by_exact_owner` | Two concurrent target failures and multiple attempts, acknowledgement only for exact pair, one refusal per owner, unrelated stream/group continues. |
| `test_capped_readiness_and_source_share_one_absolute_deadline` | Missing size/source, slow/hung read, source-verifier await, malformed intermediate rows, fake clock and real await deadline, no reset and no late success. |
| `test_capped_readiness_rechecks_every_owner_after_await` | Target, endpoint generation, daemon identity, operation, lease, trust, cancellation, and pending-start handoff invalidation. No late ready or handle mutation. |
| `test_capped_final_handle_is_identical_in_ready_result_and_cleanup` | Finalized connector/size before event, hash/equality stable, stale or later telemetry cannot replace published handle. |
| `test_capped_credential_resume_repeats_start_options` | Original cap and attempt through prompt, marker/read/submission IDs differ, repeated and retain forms, options cannot be dropped or replaced. |
| `test_capped_cleanup_uses_start_attempt_for_every_exit` | Parameterize Stop, Cancel, abandonment, source failure, local readiness timeout, async refusal, endpoint retirement, and old-daemon recovery. Assert later Stop ID differs. |
| `test_capped_cleanup_accepts_exact_receipt_with_newer_target_row` | A's successful completion with B streaming, no target-wide absence requirement, B never disconnected. |
| `test_capped_cleanup_uncertainty_retains_exact_retry_obligation` | Lost/partial/malformed reply, wrong ID, mismatch, authority failure, stopped worker still pending, `cleanup_timeout`, exact RetryCleanup. No target-only fallback. |
| `test_capped_ack_retry_after_lost_reply_preserves_newer_attempt` | Apply A failure acknowledgement, drop reply, retain local A, start B server-side, retry A, accept `already_retired`, B remains active and unchanged. |
| `test_unknown_attempt_cannot_borrow_retirement_evidence` | C at same target and A at other target return mismatch, no mutation of B or unrelated failures. |
| `test_resolution_attempt_does_not_relax_address_or_daemon_cleanup_fences` | Replaced receiver at same address, historical address reuse, replaced daemon with no old termination proof. No unsafe command. Exact old-daemon proof settles only its existing recovery obligation. |
| `test_auto_profiles_keep_existing_argv_readiness_and_cleanup` | Legacy, source, volume, new table with auto, no resolution/attempt options, optional telemetry absence, no new polling requirement. |

Keep the existing source/refusal/deadline, multi-receiver, pending-Start handoff, credential budget pause, daemon ownership, live-volume, and audio shutdown regression suites active.

### 13.4 Actor, credential, UI, and storage tests

| File and test | Required assertions |
| --- | --- |
| `tests/session/test_reconnect.py::test_resolution_refusal_is_terminal_for_current_intent` | No network timer, automatic Retry, daemon restart, or audio continuation. Explicit Retry after cleanup uses same cap with a new attempt. |
| `tests/session/test_reconnect.py::test_resolution_cleanup_timeout_blocks_until_exact_retry` | Cleanup uncertainty dominates, retained handle/intent, no duplicate start, exact retry and restored terminal diagnostic. |
| `tests/session/test_mirror_and_trust.py::test_mirror_video_size_tracks_only_current_successful_lease` | Known size, auto None overwrite, clear on new start/stop/loss/recovery, stale success cannot restore old size, source/trust guards unchanged. |
| `tests/session/test_lifecycle_regressions.py::test_capped_credential_connected_waits_for_verified_ready` | Hold acquisition pending while observer sees missing, malformed, oversize, then valid smaller dimensions. Assert notice, actor state, marker settlement, final handle and ready ordering. Oversize path never shows Connected. |
| `tests/session/test_lifecycle_regressions.py::test_capped_credential_ready_and_marker_settlement_commute` | Ready before status, status before ready, marker retirement before ready, acquisition effect before/after bridge, final connected once, no additional polling owner. |
| `tests/session/test_lifecycle_regressions.py::test_capped_resolution_refusal_suppresses_queued_credential_success` | Failure races queued success/marker completion, wrong owner/lease/daemon, cancellation and endpoint replacement, no stale notice or automatic prompt reopening. |
| `tests/session/test_pairing_integration.py::test_capped_credential_cleanup_keeps_marker_authority_independent` | Known/unknown command replies, absent/non-streaming deadline, cleanup timeout and recovery marker retained, exact Stop handoff once, no secret persistence. |
| `tests/ui/test_state_projection.py::test_encoded_mirror_size_is_read_only_and_mode_scoped` | Known and Unknown strings, Mirror-only row, stale size clearing, no Virtual mismatch/actions/picker candidates, trust/cleanup precedence. |
| `tests/ui/test_presenter.py::test_mirror_telemetry_never_becomes_virtual_resolution_candidate` | Switch modes/receivers, remembered size and proposed candidates unchanged, no preference or `ChooseResolution`/`ChangeResolution` command from telemetry. |
| `tests/ui/test_dashboard_widgets.py::test_encoded_mirror_size_label_renders_without_commands` | Object/accessibility names, both readouts, no selection, Virtual hidden state, render has no signal feedback or focusable editor. |
| `tests/ui_acceptance/test_multireceiver_flow.py::test_capped_mirror_observation_and_refusal_are_receiver_local` | Two receivers with distinct actual sizes, one async refusal, independent notices, cleanup, and UI sizes. |
| `tests/storage/test_atomic_records.py::test_mirror_telemetry_does_not_change_session_wire_bytes` | Same document with/without telemetry, exact field inventory, unchanged schema/version, both old nested stream shapes load with None. |
| `tests/storage/test_repositories.py::test_prior_session_documents_load_without_mirror_evidence` | Prior fixture documents, old source connector compatibility, startup recovery with no telemetry or policy, unknown-field refusal preserved. |
| `tests/storage/test_secret_boundaries.py::test_safe_snapshot_excludes_mirror_policy_and_size_for_custom_store` | Custom memory store sees no telemetry/stream authority, no policy/credentials in durable documents/markers/exports, Virtual preferences preserved. |
| `tests/integration/test_lifecycle_matrix.py::test_mirror_policy_survives_composed_lifecycle_continuations` | Runtime plus real manager composition through queued switch, audio decision, endpoint replacement, daemon replacement and reconnect. Observe transport calls and exact cleanup. |

Use actual transport/control status flows in the credential ordering tests. A fake that instantly returns a ready-sized handle cannot prove the required pending acquisition race. Parameterize independent refusal and eventual-success cases. A terminal oversize sample ends its attempt, and an eventual-success case uses a separate attempt.

### 13.5 Mandatory offline carried Go producer tests

Add `tests/backend/test_carried_target_resolution_patch.py`. Extend the existing patch-chain parser and missing-Go inventory in `tests/backend/test_carried_source_patch.py` to include 0005 and the new producer proof.

The entry point `test_target_resolution_patch_executes_carried_contract` must reconstruct exact complete Go production declarations after applying 0005 over the relevant 0001..0004 postimages. Preserve file boundaries and unchanged context. Compile the actual parser, decoder, sizing function, option-copy paths, status serializer, failure publication, disconnect state machine, and retirement lookup. Do not substitute Python translations or a stubbed implementation of a mechanism under test.

Use standard-library-only boundary fixtures for capture, receiver setup, encoded-frame format publication, credentials, clocks, and socket I/O. Hardware and protocol transport operations may be replaced at their existing seams. The cap, attempt comparison, fit, group selection, cleanup ownership, completion-evidence lookup, and JSON serialization must execute carried production code. Exercise the actual setup/fallback orchestration with injected candidate/preparation results. A source substring assertion alone is insufficient for retention across refreshed info or Digest retry.

Require these Go tests or equivalent package subtests with the exact categories and assertions below.

| Go test | Required producer evidence |
| --- | --- |
| `TestParseResolutionConnectAndDisconnect` | Canonical argv, audio/volume ordering, cap/ID operand validation, duplicate/out-of-order flags, final secret, no dialing on parse error, legacy argv. |
| `TestDecodeResolutionRequestStrict` | Direct socket envelopes and every malformed member/type/presence/duplicate case from section 6, before allocation. |
| `TestResolutionClientRequestEnvelopes` | Actual daemonclient serializers emit all canonical requests, legacy wrappers omit new fields, copies detach pointers. |
| `TestResolutionSnapshotAndCredentialResume` | Per-entry immutable maximum/ID, all resume matrix rows, independent audio gate, no credential delivery on stale options. |
| `TestFitVideoSize` | Pinned examples, portrait, no upscale, each limiting axis, equal fit, bounds, impossible sub-two dimension, odd candidate rounding, overflow-safe arithmetic. |
| `TestResolutionFitAfterRefreshFallbackAndDigestRetry` | Post-control and post-audio information refresh, automatic HEVC-to-H.264 and media-first fallback, Digest retry using same cap, changed fitted key cannot reuse obsolete group. Auto unchanged. |
| `TestResolutionCaptureGroupsAndEncodedSize` | Effective key and codec isolation, effective-size status pair, equal compatible key sharing, smaller actual encoder output, no source/effective-size substitution, no provisional actual telemetry, atomic actual pair publication, H.264 and HEVC. |
| `TestResolutionFailurePublishedAfterCleanup` | Hold failed cleanup, no premature failure, then exact atomic detach/publication, only closed code, two targets independent, shared group retained. |
| `TestDisconnectAttemptActiveAndDetachedFailure` | Active stop waits for exact worker/resource release, detached failure acknowledgement, ID-only limitations, repeated status does not consume failure, all response members. |
| `TestDisconnectAttemptLostReplyThenNewerAttempt` | Admit A, publish its failure, apply ack and discard response, admit B at same target, retry A, `already_retired`, B remains active with same resources, no A failure returns. |
| `TestDisconnectUnknownAttemptDoesNotMutate` | Unknown C with B active and with no target, known A at wrong target, mismatch changes no map/sink/failure, no falsely successful lookup miss. |
| `TestDisconnectAttemptJoinsInProgressCleanup` | Two exact requests, one resource owner, lost client, completion before reply, no success before join, handler wait expiry returns no completion outcome and retains owner/failure, later retry succeeds, no lock held across blocking cleanup, no self-join. |
| `TestResolutionCompletionEvidenceLifetime` | Completion retained across B and C, attempt reuse refused, daemon instance reset cannot inherit evidence, natural/legacy stop records exact completion. |
| `TestResolutionStatusEnvelopes` | Real serializer for connecting, credentials, streaming, separate effective and actual pairs, smaller encoded output, detached failures, successful disconnect outcomes and mismatch. Aggregate rules retained. |

Emit JSON traces from those production serializers with a stable `TRACE_JSON=` prefix. The Python test feeds real status envelopes through `decode_status` and disconnect envelopes through `decode_disconnect` and the adapter process-exit boundary. It must include the combined M5-01 scenario and a distinct unknown-ID control. Trace metadata may identify the fixture case but must not fabricate the envelope being decoded.

Run Go with `CGO_ENABLED=0`, `GOPROXY=off`, `GOSUMDB=off`, `GOTOOLCHAIN=local`, `GOWORK=off`, and empty `GOFLAGS`. Use local modules, bounded subprocess timeouts, and disposable `/tmp` directories. No GStreamer, installed backend, receiver, host portal, network, desktop command, or host process lookup is required. Missing Go is a hard actionable pytest failure. Keep the Git patch-parser proof independently passing when Go is missing. Update the missing-Go child selector to include all three producer proofs and expect three producer failures plus the passing Git parser test. The prerequisite regression must not invoke itself recursively.

### 13.6 Falsifiable guards

Use disposable extracted modules or worktree copies to prove the critical tests detect these isolated mistakes, with a passing baseline and restored passing control for each.

- Drop policy only in composed reconnect while leaving initial Mirror forwarding intact.
- Omit maximum or replace attempt with credential/Stop operation ID on retry/cleanup.
- Accept the resolution token on the old table or bypass an original source/ownership gate.
- Derive telemetry from receiver/source dimensions, or publish ready before final handle size.
- Accept aggregate/foreign streaming, ignore duplicate exact rows, or validate foreign oversize before row selection.
- Skip fit in H.264 fallback, refreshed-info setup, or Digest retry, or reuse an obsolete same-codec group.
- Report connected directly from raw streaming before the verified-ready join.
- Remove completion-evidence storage, evict A on B start, check active B before A's completed evidence, or treat an unknown attempt as retired.
- Drop the exact acknowledgement requirement or restore target-wide absence verification for capped cleanup.
- Serialize transient Mirror size or use it as a Virtual picker candidate.

A mutation counts as detected only when the named behavioral assertion fails after successful collection/build and the unmodified baseline passes. Tool/import errors and already-failing controls provide no proof. This verification concerns future implementation, with no mutation performed by drafting this document.

## 14. Documentation and implementation ordering

### 14.1 Required documentation changes

| Artifact | Required update |
| --- | --- |
| `app.py` argparse help | Exact option, even-size grammar, default receiver negotiation, instance-wide scope. |
| `README.md` | Launch example `airplay-linux --mirror-max-resolution 1920x1080`, omission-as-auto, maximum semantics, backend requirement, read-only actual-size display, preserved non-goals and trust/source limits. |
| `docs/operations.md` | Launch/restart-to-change policy, encoded size versus source/output size, Unknown behavior, capped credential success ordering, exact capped cleanup and cleanup retry, terminal resolution refusal. Scope the historical target-absence cleanup description to auto/legacy paths. |
| `docs/backend-compatibility.md` | All three exact tables, section 4 token matrix including historical recognition, target_resolution independence, canonical argv/redaction, raw envelopes, failure schema, completion response and lost-reply behavior. |
| `docs/backend-fork.md` | Fifth patch, measured base and ordered chain, new hash, changed production files, offline producer proof, exact five-token output and ctl table, setup/fallback changes, completion evidence lifetime, unobserved live limitations. |
| Backend test fixtures and fixture provenance | Add resolution help/status/disconnect examples from actual carried producer output. Retain old fixtures and their measured history. |

Do not rewrite a historical installed-pair receipt to claim a new backend was built or installed. Record a new build/install receipt only when that action is separately authorized and performed. Offline proof, a prepared pair, an installed pair, and a live receiver observation remain distinct evidence.

### 14.2 Implementation dependencies

1. Introduce domain values, signatures, parser tests, explicit config-to-dependency propagation, and fake call recording.
2. Define the new Go request fields, ctl parser/client serializers, third help table, and Python capability/argv contracts together.
3. Implement and execute producer fit, setup/fallback, actual encoded-size publication, failure retirement, and lost-reply completion evidence. Establish Go-to-Python trace compatibility before transport integration.
4. Update Python status/disconnect decoding, then integrate capped readiness and attempt-aware cleanup while retaining auto branches.
5. Add composed actor transitions and the credential verified-ready join. Test ready/result/marker event permutations against actual transport flows.
6. Add UI telemetry and explicit persistence exclusion, then composed multi-receiver/recovery acceptance coverage.
7. Update documentation and run focused plus full offline verification. Carry the original source/ownership/audio/Virtual suites through every stage.

Cross-layer work cannot treat the ctl argv and daemon socket as a single interface. A producer task must deliver the parser and serializer that the consumer actually calls. A passing helper fit test cannot stand in for the fallback orchestration test. A manager test that skips `compose_reconnect_handlers` cannot prove production policy retention.

## 15. Verification commands and completion evidence

These are commands for the future implementation checkout. They have no live acceptance side effects. Use a fresh short basetemp for each invocation so private Unix socket paths remain within kernel limits. Run from the repository root with its test environment installed and Go on PATH.

```bash
export QT_QPA_PLATFORM=offscreen
unset AIRPLAY_LINUX_LIVE_BACKEND AIRPLAY_LINUX_LIVE_KDE AIRPLAY_LINUX_LIVE_HARDWARE
export CGO_ENABLED=0 GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local GOWORK=off GOFLAGS=
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
command -v git
command -v go
"$PYTHON" --version
go version
```

Parse every carried patch independently.

```bash
for resolution_patch in vendor/doubletake/*.patch; do
    git apply --numstat "$resolution_patch" || exit 1
done
```

Run producer and decoder/control contracts before lifecycle tests.

```bash
"$PYTHON" -m pytest -q tests/backend/test_carried_source_patch.py tests/backend/test_carried_target_resolution_patch.py tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-b-XXXXXX)"
"$PYTHON" -m pytest -q tests/domain tests/app tests/runtime tests/testing tests/transport tests/session -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-s-XXXXXX)"
"$PYTHON" -m pytest -q tests/storage tests/ui tests/ui_acceptance tests/integration tests/acceptance tests/adapter_contracts tests/capture tests/display tests/policy tests/process tests/trust tests/diagnostics -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-u-XXXXXX)"
"$PYTHON" -m pytest -q -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-all-XXXXXX)"
git diff --check
```

Keep offline tripwires enabled and treat any attempted host boundary as a failure. Do not enable live-test environment flags merely to make a focused suite pass.

For full-chain applicability verification, use a separately available read-only local upstream clone. Substitute its actual verified path into `BACKEND_REFERENCE`, copy into a disposable directory, verify the measured commit, and apply all five patches in order. No external fetch or build in a reference clone is required.

```bash
BACKEND_REFERENCE=/absolute/path/to/verified-local-doubletake-clone
resolution_repo="$PWD"
resolution_source="$(mktemp -d /tmp/ap-res-source-XXXXXX)"
git clone --no-hardlinks --no-checkout "$BACKEND_REFERENCE" "$resolution_source/source"
git -C "$resolution_source/source" checkout --detach e18f85d07f74a3b9d49f448762d28f3b7feb3938
git -C "$resolution_source/source" rev-parse HEAD
for resolution_patch in 0001-capture-report-selected-source.patch 0002-status-report-selected-source.patch 0003-capability-tokens.patch 0004-target-volume.patch 0005-target-resolution.patch; do
    git -C "$resolution_source/source" apply --check --whitespace=error-all "$resolution_repo/vendor/doubletake/$resolution_patch" || exit 1
    git -C "$resolution_source/source" apply --whitespace=error-all "$resolution_repo/vendor/doubletake/$resolution_patch" || exit 1
done
sha256sum vendor/doubletake/*.patch
```

When native build prerequisites and cached dependencies are available in an isolated build environment, run `go test -count=1 ./...`, `go vet ./...`, and `go build ./...` there with network fetching disabled. Record unavailable native prerequisites distinctly. The mandatory standard-library-only producer proof remains required and independent. Neither successful extraction nor `git apply --numstat` proves full-chain applicability. Record which checks were actually executed.

Completion evidence must include parser and capability matrix results, Go producer traces, pending credential/readiness race results, the combined lost-reply/newer-attempt test, exact cleanup retries, Virtual compatibility, durable byte compatibility, mutation controls, full offline suite results, and patch/provenance hashes. No implementation completion claim follows from this specification alone.

No host power transition, display-manager action, session termination, installed backend replacement, commit, push, design approval, or PM ledger mutation is part of this specification-drafting task.
