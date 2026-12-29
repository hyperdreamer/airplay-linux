# Operations

## Startup and the single-instance guard

One instance owns a runtime root at a time. The guard takes an exclusive lock and records an
authenticated owner (instance UUID plus PID/start-time); a second instance exits with status 1
rather than sharing state. The lock is held for the process lifetime.

## Runtime layout

```
$XDG_RUNTIME_DIR/airplay-linux/
  airplay-linux.lock          exclusive lock
  airplay-linux.lock.owner    authenticated owner record
  instances/<instance_uuid>/  private daemon socket and instance files
```

Metadata lives under the state root (`$XDG_STATE_HOME/pi/airplay-linux` by default). It holds no
secrets: credential references come from the Secret Service, never from application metadata.

## Gated capabilities

`--check-environment` reports the available dependencies and their evidence. An unproven
capability stays unavailable. Public help and capability tokens establish the backend's
published surface; production composition separately supplies receipt-backed daemon ownership,
a credential-service witness and fresh physical-source verification. The older release-only
probe could not establish those facts. Its historical observations and the current recognition
rules are in [Backend compatibility](backend-compatibility.md).

Mirror requires complete per-stream source reporting plus a fresh, unambiguous physical-output
match. Portal metadata reports what was selected; it provides no new monitor selector. Owned
control still requires current process/socket receipts and strict teardown. A `target-volume`
token grants none of those ownership, source or trust permissions.

The host also needs KScreen observation, PipeWire, a ScreenCast portal implementation for its
desktop, and a usable Secret Service. Virtual mode additionally requires `krfb-virtualmonitor`
and its ownership association verifier. Availability must be observed on the intended host;
the offline suite supplies controlled boundaries and proves no current host readiness.

## Mirror resolution limits

`--mirror-max-resolution WIDTHxHEIGHT` sets one application-instance policy for Mirror. Omission
selects automatic sizing. A supplied `auto` value is invalid, and each maximum dimension must be
even and between 2 and 16384 inclusive. Restart the application to change the policy. Virtual
acquisitions explicitly use automatic sizing, and Mirror observations do not change Virtual
resolution authority.

Three dimensions carry different evidence. Source geometry comes from the selected portal source
and compositor match. Effective capture size is the backend-fitted canvas selected under the
maximum. Encoded size is measured from the running stream and can differ from the fitted canvas.
The Mirror readout shows verified encoded size and uses `Unknown` until it is available. The
readout is transient session state.

A capped Start requires independently recognized `target_resolution` support before connect is
dispatched. The backend fits the candidate while preserving its aspect ratio, rounds fitted
width and height down to even dimensions, and refuses an invalid or sub-2-pixel result. Automatic
sizing preserves the candidate. Refresh, codec fallback and credential continuation keep the same
cap and Start operation ID.

Readiness requires a current `streaming` status row for the exact target and Start operation ID,
with encoded dimensions inside both limits. Missing dimensions do not establish readiness. An
oversize result or `resolution_unsupported` failure is terminal and reports the `unsupported_mode`
diagnostic. The application does not schedule an automatic retry for that maximum.

Capped cleanup sends an attempt-aware disconnect with the original Start ID, including after a
credential continuation. A later Stop ID does not replace it. Cleanup settles only on a completion
reply correlated to that target and attempt. The accepted outcomes are `active_stopped`,
`failure_acknowledged` and `already_retired`. Process-lifetime completion evidence makes a lost
reply retryable while a newer attempt is active at the same target. `attempt_mismatch` leaves the
cleanup obligation unresolved. Use **Retry cleanup** to retry the original attempt-aware cleanup.

Historical target-absence cleanup remains the auto and legacy path. Resolution-capable cleanup
uses the exact attempt completion reply.

## Credential relay during Mirror

During an operator-started Mirror, the application can show a PIN or password prompt only for the
exact target row that belongs to that Start. A prompt from another target, an aggregate status field,
or a virtual-display Start cannot create the prompt. The application sends the entered value through
the proven target-bound `connect` profile and reports `Connected to <TV>.` only when that target's
status reports `streaming`.

Address continuity is the boundary for this flow. The target address and the owned daemon endpoint
are checked through Start, dispatch, status observation and cleanup. The application cannot prove
that a later device at the same address is the same physical receiver. A complete command reply is
not a streaming result. A target absent after submission or still non-streaming at the observation
deadline produces `The target was not observed streaming.` without diagnosing the cause.

For capped Mirror, credential acknowledgement and a `streaming` status are not enough to publish
success. The row must match the original target and Start ID, and its encoded dimensions must fit
the configured maximum. The credential prompt remains pending until that verified-ready observation
settles.

A command that does not produce a complete decoded reply, including service shutdown, has an unknown
outcome. The application reports `No complete command reply was received; the outcome is unknown.`
It retains a secret-free recovery marker before dispatch and keeps the target fenced. A delayed
connection may still appear after cleanup. The application does not promise frame delivery or a
remembered credential.

Stop cannot atomically cancel a credential command after dispatch. It keeps the command's original
settlement and status observation under their captured owner, transfers a pending Start handle once,
and performs target-specific disconnect cleanup. Use Stop again when the target remains present or
cleanup is still pending. A second target's `pin_required` row and an aggregate disconnect
acknowledgement do not prove that the stopped target is gone. Cleanup settles only after an exact
status row for the stopped target is absent.

Dismissing the prompt sends no command. Dismissing a recovery warning disables automatic checks only
after the durable transition succeeds. The same target remains fenced and offers
`Restart receiver to release`. That action interrupts every Mirror owned by the shared daemon, uses a
fresh private endpoint and attempt identity, and releases the target only after exact old-daemon
termination and replacement readiness are durably proven.

On application restart, the recovery marker is confirmed before any Start or ordinary daemon
reconciliation. The application resumes checks only after authenticating the recorded daemon
identity and socket. If a marker-owned check is already running, another check waits for that task
to finish. Every status read and disconnect re-resolves the marker's canonical target, generation
and original daemon. If an endpoint-changing `Restart receiver to release` advances the generation
while a check is in flight, completion re-evaluates the current durable marker after the owned task
exits and schedules its current generation when the existing eligibility checks pass. Dismissal,
retirement, replacement and application shutdown stop future scheduling. The checks report only the
exact target's observed status and never store or remember the credential. If the application is
stopped, no monitoring promise applies. A dismissed marker remains blocked until the
recovery-specific restart completes.


## Receiver volume and session mute

The **Volume** row stays visible below the primary actions, including with no receiver selected
or with an older backend. It controls only the selected receiver. A capable, streaming session
with confirmed audio and resolved trust/cleanup permits changes from 0 to 100. While a change is
pending, the readout keeps the last acknowledged value rather than displaying the requested
value as confirmed.

| Readout | Meaning |
| --- | --- |
| `30%` (or another positive integer) | Last receiver-acknowledged application level |
| `Mute` | Acknowledged level 0; slider 0 and the speaker mute action have the same effect |
| `—` | Level unknown, including a fresh stream with no level receipt |

An acknowledged positive **slider** change saves a per-receiver preference from 1 to 100 after
identity/continuity checks. The next audio-enabled Start reapplies that remembered level when
`target_volume` is proven. A saved level alone cannot enable the feature. Zero is never saved;
mute is session-local. The speaker's unmute action restores the current session's **last audible
level**, then the remembered receiver level, then 100 if neither exists. Speaker actions and
startup reapplication do not overwrite the saved preference.

If saving fails after the receiver acknowledged the change, sound state and readout keep the
applied level. The pane says **"Applied, but could not be saved."** The catalog explains:
"The receiver volume was applied but could not be saved. The previous saved level is kept."
An invalid saved volume is ignored without erasing other receiver preferences or rewriting the
record on read. Structural or identity corruption still refuses the record.

On a legacy backend the row is disabled with **"The installed backend does not support receiver
volume."** Existing target `mute`/`unmute`, connect arguments, startup/retry meanings, ownership,
source checks and timers retain their legacy behavior. Even a remembered positive level sends
no new connect flags without proven support.

### Startup, recovery and video-only decisions

With a requested starting level, only a final RTSP 200 acknowledges that level. A complete
startup rejection keeps video on the same stream and withholds audio. The catalog says:
"The starting volume could not be confirmed. Audio is withheld. Retry audio, start video only,
or stop the session." Retry reissues the requested level on that same handle. A pending or
missing receipt also leaves an explicit audio decision; a Retry samples the existing audio-start
status once. There is no added status-polling owner. An incomplete or expired setup follows the
ordinary failed-setup cleanup path.

A live level failure keeps video and the last confirmed audio state; it does not reconnect the
stream or turn an earlier audible level into a startup refusal. Audio loss clears current mute
confirmation while retaining acknowledged level history. Recovery must confirm audio again;
an applied zero receipt restores `Mute`, and an applied positive receipt restores audible state.
A close reported by another caller cannot confirm this application's audio closure.

Choosing **Start video only** immediately admits the audio-off policy and prevents further
volume/retry work for that stream. `Disabled` is published only after the current targeted close
confirms that audio producers stopped. An unconfirmed close keeps the cleanup obligation and
allows another video-only attempt or Stop. A replacement stream uses the admitted policy even
while the earlier close remains unconfirmed. The backend's audio-off latch is one-way for each
stream; enabling audio requires a new stream.

### What an acknowledgement establishes

The application remembers its own acknowledged commands. It does not sense changes made with a
receiver remote and does not read back the receiver's current gain. An acknowledgement cannot
prove that a receiver honored the requested audible gain. A 50% command maps to **-6.020600 dB**
amplitude (`20 log10(0.5)`), which is not a claim of half perceived loudness.

Implementation proof, a prepared helper build, an installed pair and a live receiver observation
are separate evidence. The [prepared-pair receipt and operator rollback](backend-fork.md#prepared-volume-helper-pair-2026-11-05)
records a build in `/tmp/av-delivery.7OYAi0` from a superseded patch revision; that pair was not
installed. The [installed final-source pair](backend-fork.md#installed-final-source-pair-2026-11-06)
records the four-token pair actually installed in `/home/bin` on 2026-11-06, its observed
help/capability contracts and the two rollback backups. Audible gain and live receiver acceptance
remain unobserved, and an already running daemon keeps its earlier executable. The receipt
contains the separate operator command groups and the two-file revert path.

### Live acceptance and residual guarantees

The automated suite uses offline fakes and private fixtures. Physical-only Mirror with real
system audio, independent receivers, remembered trust across a fresh process, Virtual output
resolution/ownership and bounded teardown still require separately authorized host/receiver
observations. No live receiver acceptance is claimed here.

Virtual output association remains correlation evidence: publication requires the exact
owner-derived name, absence from the launch baseline, a fresh unique output of the expected
size, a matching record and the owned helper alive before and after. A same-user process that
copies the exact name while the helper is live can still defeat that correlation. Daemon
ownership has the same cooperative same-user boundary.

The shipped `BackendKeyringStore` retains credential references in an adapter-local map and has
no cross-process load contract, so remembered trust across restart remains unproven. The
one-turn-gap drain in ordered shutdown is defensive redundancy; a surviving mutation in the
historical selected 62-test set is not whole-suite mutation evidence.

## Failure behaviour

- An unconfirmed release is reported as *cleanup required*, never as success. Stop is retried, not
  assumed.
- A valid virtual output is preserved across transport-only failure. Stop, helper failure and an
  abandoned challenge are the cases that tear it down.
- Whole-application shutdown is bounded at 15 seconds and escalates rather than hanging.

## Diagnostics

Every message comes from an allowlisted catalog: a fixed code, a fixed message and the recovery
actions that apply. `--diagnostics` prints them without touching any receiver.
