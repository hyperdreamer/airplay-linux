# AirPlay Linux

Mirror a **physical monitor** from a Linux desktop to AirPlay receivers (Apple TV and
AirPlay-enabled smart TVs), with system audio, or give a TV its **own virtual display** so the
desktop layout is not disturbed.

This is the AirPlay **sender**. It does not receive AirPlay.

## Requirements

- Linux with KDE Plasma 6 on Wayland for the guaranteed v1 environment. Other desktops are
  capability-gated: whatever cannot be proven is reported unavailable rather than attempted.
- Python >= 3.12 and PySide6 >= 6.6,<7.
- `doubletake` / `doubletake-ctl` for the AirPlay transport. The application does not implement
  AirPlay authentication itself.
- PipeWire and xdg-desktop-portal for capture; a Secret Service provider for remembered trust;
  `kscreen-doctor` for display observation; optionally `krfb-virtualmonitor` for virtual outputs.

Nothing is installed automatically. `airplay-linux --check-environment` reports what is present.

## Running

```sh
airplay-linux                  # start the dashboard
airplay-linux --diagnostics    # print the diagnostic catalog and exit (read-only)
airplay-linux --check-environment
airplay-linux --mirror-max-resolution 1920x1080
```

The dashboard Settings button saves an app-wide Mirror maximum for the next launch. Automatic
clears the saved maximum and uses receiver negotiation. An explicit
`--mirror-max-resolution WIDTHxHEIGHT` value takes priority over the saved GUI setting. A supplied
CLI value must be `WIDTHxHEIGHT` with even dimensions from 2 through 16384; `auto` is not an
accepted CLI value. The policy applies to every Mirror started by this application instance, so GUI
changes take effect after restarting the application. The backend must independently prove
target-resolution support before a capped Start is dispatched. The readout reports the actual
encoded dimensions when they are verified and shows `Unknown` while that observation is unavailable.
Source geometry, backend-fitted capture size and actual encoded size are separate measurements. The
setting does not create per-receiver preferences and does not set Virtual display resolution.

## Two modes

- **Mirror** sends an existing physical monitor. It never creates a virtual output.
- **Virtual display** creates an OS-level output at the receiver's native resolution and sends
  that. The output survives transport-only failures (Wi-Fi blips, receiver reboots, daemon
  restarts); a helper failure invalidates the source and triggers ordered cleanup.

The two modes are mutually exclusive per receiver and independent across receivers.

## What this build can and cannot do

The owned-daemon epoch is active. Production control uses `EvidenceAuthority` to join an
application-owned launch receipt to the current daemon process, private socket entry, kernel socket
row, peer credentials, file-descriptor holder and endpoint generation. Registry, supervisor,
transport and control share this authority. Teardown requires a pidfd, stage-complete evidence and
fresh verification after opening the pidfd; unresolved evidence retains a cleanup obligation.

This is a **cooperative same-user guarantee**. Another process with the same UID can inspect or
modify user-owned files and processes; this is not isolation from a malicious same-user process.
Old, foreign, ambiguous, replaced or unreadable ownership evidence is refused before control or
signals. A same-user process that impersonates the expected entry and argv remains indistinguishable
under this guarantee. Reported geometry does not attest the compositor's actual pixels. A receiver
can later require pairing that this application cannot service, and remembered trust still does not
survive an application restart. A crash requires reconciliation of durable receipts and a new endpoint
generation before replacement.

Mirror requires every activation prerequisite: owned daemon control, durable receipts, endpoint
verification, strict teardown, shared authority, a credential-service witness and the wired source
verifier. Missing prerequisites produce a named `dependency_incompatible` refusal with no backend
launch. The credential witness uses private user/network namespaces and two isolated backend
legs before registry construction; its file-backed evidence must prove the service, positive and
negative legs. Isolation is proved from inside the child: the spawner records its own user and
network namespace pins in the child's argv and the child requires both to differ, because a
process inside a user namespace may not read its parent's `/proc/<pid>/ns` entries. Public
admission requires `owned_daemon_control`, `keyring` and `multi_target`.

A complete backend chain advertises `capabilities-v1`, `status-source`,
`status-source-complete`, `target-volume` and `target-resolution`. The pair installed in
`/home/bin` is the historical four-token build recorded in [docs/backend-fork.md](docs/backend-fork.md)
and does not establish target-resolution support. Capped starts remain unavailable until the
installed sender and ctl both match the fifth-patch contract. Recognition requires the matching
sender/ctl help surface as well as the tokens, so a later or foreign build cannot inherit this
profile. The upstream fork branch `capture-report-selected-source` advertises no tokens, so it is
not an installation candidate.

Startup capability evidence is derived from the composition's own admission result, not from the public
help probe: the report sees exactly the `owned_daemon_control`, `keyring`, `physical_source` and
`multi_target` values the transport is built with, so it can never refuse a mode the transport would
admit. A backend probe that produced no features keeps its own typed refusal (a missing `doubletake` is
reported as a missing command, not as a withheld derived flag). Mirror therefore requires the installed
complete build *and* a passing runtime chain: private runtime root, private user/network namespace for
the credential witness, a Secret Service provider, one physical KScreen inventory and a fresh source
verification. A host without a Secret Service keeps Mirror gated with the credential leg named.

Before publishing a Mirror stream, the application matches that target's reported monitor type,
complete size and signed position against one fresh KScreen inventory of the requested physical
output. Window or virtual sources, missing position, a different monitor or ambiguous geometry
produce `unsupported_source`.

During an operator-started Mirror, a proven `credential_relay` profile can present a PIN/password
prompt for the started target. A capped acquisition retains the Start operation ID through
credential submission, status observation, refusal and cleanup. The application reports success
only when that exact target and attempt are streaming and the reported encoded dimensions fit the
configured maximum. A command reply alone does not establish success, and a non-streaming result
does not identify why the target did not stream. The application never stores or remembers the
entered credential. Virtual-display starts use automatic video sizing and Mirror telemetry cannot
change their resolution authority. Virtual-display starts do not produce a credential prompt.

The public backend still withholds `foreground_control`, `owner_handshake`, `target_bound_pairing`,
`provisional_commit`, `cancel_pairing`, `revoke_pairing`, `audio_restart` and `query_modes`. The
credential relay is separate from transactional pairing. Startup diagnostics name the selected
authority, failed credential leg, missing complete-source or inventory evidence and withheld flags.
The fixture-only application-contract profile retains its original handshake and pairing
prerequisites.

Routine tests use fake process, control, runtime, clock, scheduler, ownership and filesystem
boundaries. They do not use a live receiver, production daemon or KDE session. The vendored receiver
requires Go 1.22 or newer to build. The host Go 1.14.2 toolchain is below that prerequisite, and no
host receiver build is part of routine verification.

`--check-environment` reports capability evidence; [docs/operations.md](docs/operations.md) has the
operator checks and [docs/backend-compatibility.md](docs/backend-compatibility.md) records the backend
surfaces. Discovery, receiver listing and device inspection remain available when streaming is gated.
