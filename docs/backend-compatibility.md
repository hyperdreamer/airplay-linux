# Backend compatibility

This project pins the control contract to the published `doubletake` 0.5.0
release. The evidence was collected from the Arch `doubletake-bin` 0.5.0-1
package and the upstream release source:

- Release tag: [`v0.5.0`](https://github.com/omarroth/doubletake/releases/tag/v0.5.0)
- Annotated release tag object: `c896e3689ab85c3ed520e502308dedfbb5a4c221` (the `v0.5.0` tag)
- Peeled source commit: [`e18f85d07f74a3b9d49f448762d28f3f7feb3938`](https://github.com/omarroth/doubletake/commit/e18f85d07f74a3b9d49f448762d28f3f7feb3938)
- Sender source: [`internal/daemon/daemon.go`](https://github.com/omarroth/doubletake/blob/e18f85d07f74a3b9d49f448762d28f3f7feb3938/internal/daemon/daemon.go)
- Client source: [`internal/daemon/daemonclient/client.go`](https://github.com/omarroth/doubletake/blob/e18f85d07f74a3b9d49f448762d28f3f7feb3938/internal/daemon/daemonclient/client.go)

The captured command output is retained in:

- `tests/fixtures/backend/doubletake-0.5-help.txt`
- `tests/fixtures/backend/doubletake-ctl-0.5-help.txt`
- `tests/fixtures/backend/status-0.5.json` (concurrent PIN-waiting and streaming)
- `tests/fixtures/backend/status-0.5-password.json` (password-waiting and streaming)

The historical source record above and `contract-v1.json` contain a transcription discrepancy:
they spell the peeled commit `e18f85d07f74a3b9d49f448762d28f3f7feb3938`. Fresh local
`rev-parse` of the supplied tag and HEAD of the prepared clone both return
**`e18f85d07f74a3b9d49f448762d28f3b7feb3938`**. The prepared pair uses this measured commit.
The older strings/links remain recorded fixture provenance and must not substitute for the
[measured build identity](backend-fork.md#prepared-volume-helper-pair-2026-11-05).

## Recognized help and capability contracts

The historical v0.5 release capture, the locally extended volume surface and the target-resolution
surface are three exact accepted ctl tables. The sender retains the pinned flag set, optionally
plus the existing `-capabilities` flag. The volume and resolution patches add no sender flag or
profile name.

The legacy ctl command table is:

```text
  status                              Show daemon state and all active streams
  discover                            Discover AirPlay devices on the network
  devices                             List cached discovered devices
  connect [target] [PIN-or-password]  Start mirroring (to target IP, or first free device)
  pin <PIN-or-password>               Submit pairing credentials for a waiting device
  disconnect [target]                 Stop mirroring (all streams, or only the given IP)
  mute [target]                       Mute mirrored audio (all streams, or only the given IP)
  unmute [target]                     Unmute mirrored audio (all streams, or only the given IP)
```

Patch 0004 carries this extended table, with the three changed/new rows in connect, volume,
audio, pin order:

```text
  status                              Show daemon state and all active streams
  discover                            Discover AirPlay devices on the network
  devices                             List cached discovered devices
  connect [target] [--audio on|off] [--volume <0-100>] [PIN-or-password]  Start mirroring (to target IP, or first free device)
  volume <0-100> [target]             Set mirrored audio level (all streams, or only the given IP)
  audio off [target]                  Close mirrored audio (all streams, or only the given IP)
  pin <PIN-or-password>               Submit pairing credentials for a waiting device
  disconnect [target]                 Stop mirroring (all streams, or only the given IP)
  mute [target]                       Mute mirrored audio (all streams, or only the given IP)
  unmute [target]                     Unmute mirrored audio (all streams, or only the given IP)
```

The target-resolution ctl table is:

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

Recognition checks the complete argument-signature table and each table's existing summary and
scope requirements. The third table also requires exact summaries and a closed advertisement token
set. Each of `volume` and `audio` must independently affirm **"only the given IP"** without a
negation. Each target-scoped `disconnect`, `mute` and `unmute` row keeps its existing scope check.
A scope statement on another row cannot prove an operation.
The five-token advertisement produced by the full carried chain is exactly:

```text
capabilities-v1
status-source
status-source-complete
target-volume
target-resolution
```

| Help and token evidence | Recognition |
| --- | --- |
| Exact legacy table, pinned sender | `doubletake-0.5`, `target_volume=false`, `target_resolution=false` |
| Exact legacy table, source sender plus `capabilities-v1` and `status-source` | `doubletake-0.5+source`, source reporting enabled, `target_volume=false`, `target_resolution=false` |
| Exact volume table, either accepted sender, `capabilities-v1`, `status-source`, `target-volume` | Sender-derived profile, `target_volume=true`, `target_resolution=false` |
| Exact resolution table, either accepted sender, the volume requirements and `target-resolution` | Sender-derived profile, `target_volume=true`, `target_resolution=true` |
| Exact resolution table with its required schema/source/volume tokens and no `target-resolution` | Auto and credential relay recognized, `target_volume=true`, `credential_relay=true`, `target_resolution=false` |
| Coherent historical legacy/source/volume evidence above, with additional unrelated tokens or `target-resolution` | Existing auto and credential-relay recognition, sender-derived profile and historical volume result, `target_resolution=false` |
| Exact resolution table with an unknown extra token or missing a required schema/source/volume token | `doubletake-unknown`, public feature booleans false, whole-surface refusal |
| Legacy table advertising `target-volume`, volume table missing required schema/source/volume tokens, or source sender missing schema/source tokens | Existing incoherent-pair refusal, `doubletake-unknown`, public feature booleans false |
| Partial or malformed command table, third-table signature/summary mutation, negated or borrowed required scope, or unknown sender surface | `doubletake-unknown`, public feature booleans false, whole-surface refusal |

`status-source-complete` independently enables complete source reporting. It is optional for
recognizing `target_resolution`, while Mirror admission still requires complete source evidence.
`target_resolution` is its own public capability. It grants no ownership, keyring, physical-source,
credential-transaction or trust authority. A helper/ctl mismatch cannot establish a profile.

The carried 0005 ctl `usage()` emits the third table above. The executable carried-source
regression builds the ctl main, executes its help and the sender's carried help/advertisement path,
and passes those outputs through `features_from_help` before constructing capped argv.
The full five-patch native build also verifies this help-to-capability handoff.

## Typed operations and receipts

All application commands use `doubletake-ctl -socket <explicit-private-path> ...`. Status,
discover and devices are read operations. Connect, disconnect, mute and unmute retain their
published target forms. The relay's two recognized credential profiles use the target-first forms
below.

The legacy profile invokes

```text
doubletake-ctl -socket SOCKET connect TARGET CREDENTIAL
```

The extended profile invokes

```text
doubletake-ctl -socket SOCKET connect TARGET [--audio on|off] [--volume N] CREDENTIAL
```

The extended flags preserve the audio and initial-volume choices captured by the owning Start.
They are used only when the extended help table, source tokens and target-volume token are all
proven. A profile that cannot carry those original choices is refused before process creation. The
credential is one final argv element. `ProfileCommand.secret_indices` contains exactly
`len(argv) - 1`, and every redacted argv projection replaces that element with the fixed redaction
token. The historical targetless `pin` command is never invoked.

The capped connect form appends `--max-resolution WIDTHxHEIGHT` and
`--attempt-id <Start-ID>` after the optional audio/volume choices. The canonical Mirror form is

```text
doubletake-ctl -socket SOCKET connect 192.0.2.10 --audio off --max-resolution 1920x1080 --attempt-id START_ID
```

A credential continuation uses the same target and Start ID, with the credential as the final
argv element:

```text
doubletake-ctl -socket SOCKET connect 192.0.2.10 --audio on --volume 30 --max-resolution 1920x1080 --attempt-id START_ID CREDENTIAL
```

`ProfileCommand.secret_indices` contains only `len(argv) - 1` for that credential-bearing form.
Redacted argv replaces the final element. Capped acquisition uses `str(start_context.operation_id)`
for connect, credential continuation, status correlation, refusal and cleanup. If the backend has
not independently proved `target_resolution`, the capped connect is refused before process
creation.

### Target-resolution request and status wire forms

The ctl sends the following resolution-bearing connect envelope. Audio and volume fields remain
optional, and `pin` is present for credential continuation.

```json
{"cmd":"connect","target":"192.0.2.10","audio":false,"max_resolution":{"width":1920,"height":1080},"attempt_id":"START_ID"}
```

An attempt-aware terminal refusal cleanup uses

```json
{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"START_ID","resolution_failure_ack":true}
```

Resolution-bearing request envelopes reject duplicate JSON member names, unknown fields, malformed
attempt IDs and invalid maximum dimensions before request handling. A supplied maximum is an exact
pair of even integers in the inclusive range 2 through 16384 and requires target and attempt ID.

A streaming status row distinguishes fitted and encoded dimensions:

```json
{"device":"TV","device_ip":"192.0.2.10","state":"streaming","attempt_id":"START_ID","effective_width":1000,"effective_height":562,"video_width":996,"video_height":560}
```

A terminal failure appears in the top-level status envelope as

```json
{"ok":true,"state":"idle","has_audio":false,"audio_muted":false,"resolution_failures":[{"target":"192.0.2.10","attempt_id":"START_ID","code":"resolution_unsupported"}]}
```

The only resolution failure code is `resolution_unsupported`. The Python domain diagnostic is
`unsupported_mode`. Status observations are eligible only when the row target and attempt ID both
match the current Start. Missing or malformed encoded dimensions do not establish capped readiness.

Attempt-aware disconnect replies have a fixed target, attempt ID and typed outcome. Outcomes are
`active_stopped`, `failure_acknowledged`, `already_retired` and `attempt_mismatch`. A successful
reply for the original attempt remains valid while a newer attempt is streaming at the same target.
The daemon retains completion evidence for its lifetime, so repeating cleanup after a lost reply can
return `already_retired`. A replacement daemon has a different owner identity and does not inherit
that evidence. A timeout or mismatched reply keeps cleanup pending for `RetryCleanup` with the
original Start ID.

The target-resolution capability is public help/token evidence only. It does not supply the private
receipt-backed ownership, endpoint, physical-source, credential-service, trust or cleanup authority
used by production composition.

The `connect` row proves credential relay only when its signature and exact pinned summary match the
recognized table. Extended `volume`, `audio`, `disconnect`, `mute` and `unmute` rows each need an
exact `[target]` declaration and their own affirmative `only the given IP` wording. A scope claim
from another row cannot prove a command. There is no `audio on` command. A complete command reply
still requires target-specific status observation before the UI reports success.

Legacy saved levels cannot send extended flags. Target mute and unmute retain their existing
semantics. The credential value is transient and is never placed in session metadata, recovery
markers, journals, diagnostics or exports.

Target-scoped live changes use `volume N T`, and closure uses `audio off T`. These target-volume
commands remain separate from credential relay. Status retains `ok`, `state`, audio fields,
`needs_credential`, `credential_kind`, legacy `needs_pin` and per-stream identity. Credential kinds
decode only as `pin` or `password`; unknown values refuse. Optional `streams[i].volume` is an exact integer 0..100;
`volume_state` is unrequested/pending/applied/refused;
`audio_closed` is an exact boolean. Missing evidence stays absent, applied requires a level,
and present null/invalid members refuse decoding. These facts never come from an aggregate or
another stream. Successful live volume/close replies contain full status for the exact target;
a connect acknowledgement carries no volume receipt. The existing audio-start status read
carries the receipt, with no additional polling owner.

Only a receiver RTSP 200 acknowledges a requested level. Remote-control changes are not sensed,
and an acknowledgement cannot prove the receiver honored audible gain. Operational readouts,
last audible restore, save failures and audio decisions are described in [Operations](operations.md).

## Credential relay and authorization boundaries

The relay recognizes two complete ctl help tables, the published `doubletake` 0.5.0 legacy table
and the exact extended target-volume table from the pinned patch chain. Each must match the full
argument-signature inventory. Credential relay additionally requires the exact `connect` signature
and pinned `Start mirroring (to target IP, or first free device)` summary. Partial, malformed,
contradictory or negated help fails closed. The source-reporting sender surface is a separate
accepted profile and requires its own advertised source tokens.

`credential_relay` is independent from `owned_daemon_control`, `keyring`, physical-source
identity and transactional trust capabilities. The runtime's `keyring` capability comes from its
three-leg credential-service proof. Public Mirror Start admission requires composed
`owned_daemon_control` and `keyring`, together with the remaining mode evidence. The profile's
`keyring == false` does not negate the composed runtime keyring proof. The relay does not enable
`target_bound_pairing`, `provisional_commit`, `cancel_pairing` or `revoke_pairing`, and it never
enters the transactional pairing coordinator or claims remembered pairing.

Credential dispatch uses the existing `EvidenceAuthority` path. Each authorization callback
rereads the complete durable launch-receipt set and validates the exact daemon instance, process
identity, private runtime directory, explicit socket path and endpoint generation. Cached receipt
proof cannot authorize a later command. The same target and daemon identity remain required through
credential dispatch, status observation and target-specific cleanup.

The separate `target_volume` capability requires the exact extended control table, source tokens and
target-volume token. It proves that the extended audio and volume arguments can be preserved. It
does not grant ownership, keyring, source identity or transactional pairing authority.

## Public evidence and composition evidence

The public help/token decoder leaves foreground control, owner handshake, physical/virtual
source identity, keyring transactions, target-bound pairing, provisional commit, cancellation,
revocation and mode querying unproven. `-daemonize`, `-cred-backend keyring` and capture flags
alone cannot prove those permissions. The four transaction flags remain false. The credential relay
uses a separate secret-redacted transport call and does not activate transactional pairing.

Current production composition can derive `owned_daemon_control` from receipt-backed launch,
endpoint and teardown evidence, `keyring` from its isolated credential-service witness, and
physical-source eligibility from complete source reporting plus a fresh KScreen verifier.
The public `owner_handshake`/`foreground_control` flags stay false; receipt-backed transport
admission uses its own authority. Every start, mutation and cleanup still checks the current
receiver, daemon, endpoint, lease and trust evidence. Missing or stale evidence refuses.
These implementation facts do not establish a live receiver result. The
[2026-11-05 prepared-pair receipt](backend-fork.md#prepared-volume-helper-pair-2026-11-05)
records the build prepared in `/tmp/av-delivery.7OYAi0` from a superseded patch revision, which was
not installed. The [2026-11-06 installed final-source pair](backend-fork.md#installed-final-source-pair-2026-11-06)
records the four-token pair installed in `/home/bin`, its measured source/patch/binary hashes,
Go/native versions, observed sender token and ctl help contracts, the production probe result and
both rollback backups. The older installations below that receipt remain dated historical evidence.

## Historical release-only ownership observations

The following receiver-free spike predates the 2026-11-05 volume work and describes unmodified
v0.5.0. It is retained as historical evidence about the release's launch surface. The current
receipt-backed composition is described above and in [Backend activation](backend-fork.md#activation-in-the-application).

### What the backend offers (observed, receiver-free spike)

- Foreground launch without `-daemonize` **ignores** `-socket`, creates no control socket, and begins streaming to a
  discovered device immediately.
- `-daemonize` creates the control socket at the requested private path, logs `[daemon] listening on <path>`, starts mDNS
  discovery, and idles: `ctl status` returns `{"ok": true, "state": "idle"}`.
- The control socket exists after a kill only until the owning process dies; killing the owner removes it.

### What the backend does not offer

- **No authenticated control channel.** `doubletake-ctl` exposes `status`, `discover`, `devices`, `connect`, `pin`,
  `disconnect`, `mute`, `unmute` and a `-socket` override. There is no owner token, no handshake, no per-connection
  identity, no privilege separation.
- Consequently **any process running as the same user can drive the daemon**: start streams, disconnect other targets, and
  mute or unmute audio. The socket is protected only by filesystem permissions.
- The `-cred-backend keyring` flag selects where the backend stores *pairing* secrets; it says nothing about control
  authority, and selecting it is not evidence that the Secret Service is reachable or usable.

### The consequence for this design

Ownership can only be established from secondary evidence — per-instance `0700` runtime directory, launch receipt, socket
inode to owning pid, `start_ticks`, and a pidfd-bounded termination. That evidence is sufficient for a **cooperative
same-user environment**, where no process is trying to impersonate our daemon. It is **not** sufficient against a
malicious same-UID process, which can bind the socket first, rewrite a receipt it can read, or simply issue its own
commands to the daemon.

The earlier design considered authenticated backend control and a cooperative single-user
ownership model. The implemented receipt-backed authority adopts the latter boundary and
refuses incomplete evidence. It does not claim authenticated backend control or promote the
public `owner_handshake` flag. The release observations above explain that residual limit;
they no longer imply that all production transport admission is unconditionally disabled.

## Historical release-only source observations

Mirror mode's promise is specific: send **a chosen physical monitor**, and never a virtual or helper-created output. The
design treats that restriction as a safety property (HR-03), not a preference, because mirroring an inferred source would
send the wrong screen or a display the application itself created.

The unmodified v0.5.0 backend examined in the historical spike could not express that request:

- `doubletake` has **no source, monitor or output selector**. Its capture is the desktop as a whole on Wayland.
- The original spike also recorded X11 window selectors and a synthetic test pattern; neither
  established Wayland output identity.
- Consequently the application's `physical_source` affirmation cannot be proven: the backend cannot be told which monitor
  to send, and it does not report which one it captured.

This remains independent of daemon ownership: a private owned socket alone cannot establish
which output was captured. The source-reporting chain now supplies complete per-stream portal
metadata, and the application correlates it with fresh compositor identity and ownership
exclusions before ready. It still adds no source-selector flag. The historical prerequisites
and their present implementation boundaries are:

| Prerequisite | Unmodified v0.5.0 evidence | Current composition requirement |
| --- | --- | --- |
| owned daemon control | No authenticated backend channel | Current receipt/endpoint authority and strict teardown in the cooperative same-user scope |
| physical source identity | No monitor selector or source report | Complete source tokens, per-stream metadata and a unique fresh physical-output match |
| credential service and pairing transactions | Storage selector alone proves neither | Isolated service witness; pairing transaction gates remain independent |

Virtual mode separately requires an available helper and its exact ownership association.
Neither source metadata nor the new volume token establishes those facts. Live host/receiver
acceptance is separate from the offline implementation evidence.

## Application contract fixture

`tests/fixtures/backend/contract-v1.json` is an application adapter-contract
fixture. Its `provenance` is `application-contract-fixture` and
`live_support_proven` is `false`. Its capability matrix is test evidence for
the adapter's gates only; it is not a claim that an installed `doubletake` 0.5
daemon implements protocol v1.

Live verification is optional and must be performed against a disposable,
explicit private socket. It is never part of capability negotiation and no
live sender is launched during contract discovery.
