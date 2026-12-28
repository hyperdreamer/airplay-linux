# Mirror Target Resolution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use the deterministic
> subagent-driven-development controller to implement this plan task-by-task.
> Leave every checkbox unticked. The controller state is the progress record.

**Goal:** Add an instance-wide Mirror maximum encoded-canvas policy that preserves receiver negotiation under `auto`, carries an exact attempt through backend setup and cleanup, reports actual encoded size, and leaves Virtual resolution semantics unchanged.

**Architecture:** The immutable `ManagerDeps.mirror_video_policy` is the only application policy authority. Mirror lifecycles pass that policy into a target-bound transport, while Virtual lifecycles pass an explicit auto policy. The Python control adapter proves a complete third backend surface before emitting cap options, and the carried Go producer validates, fits, encodes, reports, and retires each target-and-attempt pair. Readiness, credential reporting, cleanup, session projection, persistence, and UI each consume typed evidence from their existing ownership boundary.

**Tech Stack:** Python 3.12 dataclasses, argparse, asyncio, pytest, pytest-asyncio, PySide6, existing AirPlay domain and process adapters, carried Go source reconstructed from the local patch chain, standard-library-only Go producer proof, and Git patch parsing.

## Global Constraints

- Omission selects auto. `MirrorVideoPolicy(max_size=None)` is the default everywhere.
- One immutable `ManagerDeps.mirror_video_policy` controls every Mirror acquisition in the application instance.
- The public option is `--mirror-max-resolution WIDTHxHEIGHT`. A supplied `auto` value is invalid.
- Maximum dimensions are even integers from 2 through 16384 inclusive. Existing generic `Size` semantics remain unchanged.
- Virtual acquisitions explicitly use auto. Mirror telemetry never changes Virtual resolution authority.
- Capped acquisition requires independently proved `BackendFeatures.target_resolution`. Missing support returns `unsupported_operation` before connect dispatch.
- A capped attempt uses `str(start_context.operation_id)` throughout connect, credential resume, status, refusal, and cleanup.
- Capped readiness requires a current exact-target, exact-attempt streaming row and verified encoded dimensions within both limits.
- The only asynchronous resolution failure code is `resolution_unsupported`. Its domain diagnostic is `unsupported_mode`.
- Every capped cleanup uses attempt-aware disconnect with the original Start ID. A later Stop ID never replaces it.
- Successful exact cleanup requires an attempt-correlated completion response. Another active attempt at the target does not invalidate that response.
- Daemon-lifetime completion evidence makes an applied acknowledgement retryable after its reply is lost, including while a newer attempt is active.
- `StreamHandle.video_size` and `SessionSnapshot.mirror_video_size` are transient observations. Durable session and receiver schemas retain their existing meaning.
- Historical accepted legacy, source, and volume help profiles retain their existing auto and relay recognition behavior. The new third control table has the closed token rules in the specification.
- Preserve source verification, complete portal geometry, physical-monitor correlation, helper-owned output exclusion, receipt-backed daemon ownership, endpoint generations, lease and operation fencing, credential-marker durability, trust fencing, ordered resource release, audio policy, volume semantics, and independent concurrent receivers.
- Do not add a per-receiver maximum preference, settings panel, live policy change, exact-size requirement, physical-monitor mode change, sender-wide resolution flag, new source selector, receiver-mode inference, transactional pairing feature, remembered trust guarantee, or background retry loop for an unsupported maximum.
- Add `vendor/doubletake/0005-target-resolution.patch` after the four existing patches. Preserve the existing four patch files byte-for-byte and preserve their recorded SHA-256 values.
- The measured peeled upstream base for new patch application records is `e18f85d07f74a3b9d49f448762d28f3b7feb3938`. Historical fixture comments containing the alternate typo remain historical evidence.
- Keep `CONTROL_TIMEOUT` at 5.0 seconds, `CONNECT_STREAMING_TIMEOUT` at 20.0 seconds, `PERMISSION_WAIT_TIMEOUT` at 300.0 seconds, `SOURCE_TIMEOUT` at 5.0 seconds, `SOURCE_POLL_INTERVAL` at 0.1 seconds, `STATUS_FAILURE_BUDGET` at 3, transport/application shutdown at 15.0 seconds, daemon attempt-disconnect wait at 4.0 seconds, and the daemon socket request deadline at 30 seconds.
- Share one absolute post-stream source and encoded-size verification deadline. Start it at the first exact-target, exact-attempt streaming row. Do not add a resolution background poller or reset an existing budget when a foreign or malformed observation arrives.
- Run offline checks with `AIRPLAY_LINUX_LIVE_BACKEND`, `AIRPLAY_LINUX_LIVE_KDE`, and `AIRPLAY_LINUX_LIVE_HARDWARE` unset. Use `CGO_ENABLED=0`, `GOPROXY=off`, `GOSUMDB=off`, `GOTOOLCHAIN=local`, `GOWORK=off`, and an empty `GOFLAGS` for carried Go proofs.
- Do not perform a host power action, session-host action, display-manager action, session termination, or signal against the PM host. The implementation and verification plan has no such step.

## Task 1: Add the Mirror policy and transient evidence domain contracts

**Implementer tier:** Standard

**Lane/category:** Foundation / domain contracts

**Dependencies:** None

**Files:**

- Modify: `src/airplay_linux/domain/resources.py:172-271`
- Modify: `src/airplay_linux/domain/operations.py:114-131`
- Modify: `src/airplay_linux/domain/records.py:315-368`
- Modify: `src/airplay_linux/domain/relay.py:35-48`
- Test: `tests/domain/test_contracts.py`
- Test: `tests/domain/test_credential_relay.py`

**Interfaces:**

- Consumes: Existing `Size(width: int, height: int)`, `StreamHandle`, `SessionSnapshot`, and `RelayStartOptions` definitions.
- Produces: `MirrorVideoPolicy(max_size: Size | None = None)` as a frozen keyword-only value.
- Produces: `_validate_mirror_size(name: str, value: object) -> None`, which accepts `None` or an exact `Size` with positive even axes in the existing 1..16384 bounds and raises the fixed type/parity errors required by the specification.
- Produces: `StreamHandle.video_size: Size | None = None`, validated by `_validate_mirror_size` without changing existing handle identity fields.
- Produces: `SessionSnapshot.mirror_video_size: Size | None = None`, validated by `_validate_mirror_size` and excluded from `SessionSnapshot.idle` output by its default.
- Produces: `RelayStartOptions.mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()` and `RelayStartOptions.attempt_id: str | None = None`, with exact policy validation and the attempt token grammar reserved for the transport boundary.

### Step 1: Write the failing domain tests

Add these tests before implementation. Keep the generic `Size` constructor odd-dimension behavior unchanged.

```python
from dataclasses import FrozenInstanceError, replace
from uuid import UUID

import pytest

from airplay_linux.domain.operations import (
    InstanceId, LeaseId, OperationId, StreamHandle,
)
from airplay_linux.domain.records import SessionSnapshot
from airplay_linux.domain.relay import RelayStartOptions
from airplay_linux.domain.resources import (
    AudioPolicy, MirrorVideoPolicy, Size,
)


def test_mirror_video_policy_is_frozen_auto_by_default():
    policy = MirrorVideoPolicy()
    assert policy == MirrorVideoPolicy(max_size=None)
    assert hash(policy) == hash(MirrorVideoPolicy())
    assert policy.max_size is None
    with pytest.raises(FrozenInstanceError):
        policy.max_size = Size(width=1920, height=1080)


@pytest.mark.parametrize("bad", [True, False, (1920, 1080), "1920x1080", object()])
def test_mirror_video_policy_rejects_non_size_values(bad):
    with pytest.raises(TypeError, match="mirror maximum must be a Size or None"):
        MirrorVideoPolicy(max_size=bad)


@pytest.mark.parametrize("size", [
    Size(width=2, height=2),
    Size(width=16384, height=16384),
])
def test_mirror_video_policy_accepts_even_edges(size):
    assert MirrorVideoPolicy(max_size=size).max_size == size


@pytest.mark.parametrize("size", [
    Size(width=3, height=1080),
    Size(width=1920, height=5),
])
def test_mirror_video_policy_rejects_odd_dimensions(size):
    with pytest.raises(ValueError, match="mirror maximum dimensions must be even"):
        MirrorVideoPolicy(max_size=size)


@pytest.mark.parametrize(("width", "height", "admitted"), [
    (2, 2, True),
    (16384, 16384, True),
    (3, 1080, False),
    (1920, 5, False),
    (1, 1080, False),
    (0, 1080, False),
    (16385, 1080, False),
])
def test_mirror_video_policy_requires_even_bounded_size(width, height, admitted):
    if width == 0 or width > 16384:
        with pytest.raises(ValueError):
            Size(width=width, height=height)
        return
    size = Size(width=width, height=height)
    if admitted:
        assert MirrorVideoPolicy(max_size=size).max_size == size
    else:
        with pytest.raises(ValueError, match="mirror maximum dimensions must be even"):
            MirrorVideoPolicy(max_size=size)


def test_mirror_video_evidence_types_validate_without_changing_virtual_types():
    base = SessionSnapshot.idle(RECEIVER)
    assert base.mirror_video_size is None
    assert replace(base, mirror_video_size=Size(width=1920, height=1080)).mirror_video_size == Size(width=1920, height=1080)
    handle = StreamHandle(
        receiver_id=RECEIVER, endpoint_generation=1, endpoint_fingerprint="fp",
        backend_stream_id="stream", daemon_instance_uuid=InstanceId(UUID(int=1)),
        lease_id=LeaseId(UUID(int=2)), start_operation_id=OperationId(UUID(int=3)),
        video_size=Size(width=1280, height=720),
    )
    assert handle.video_size == Size(width=1280, height=720)
    with pytest.raises(ValueError):
        replace(base, mirror_video_size=Size(width=1279, height=720))
    assert Size(width=1279, height=720).width == 1279
    assert RelayStartOptions(
        target_volume_proven=False, audio=AudioPolicy(), initial_volume=None,
    ).mirror_video_policy == MirrorVideoPolicy()
```

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/domain/test_contracts.py tests/domain/test_credential_relay.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t1-red-XXXXXX)"`

Expected result: FAIL because the new domain class, fields, and relay members do not exist.

### Step 2: Implement the smallest domain contract

Add the policy and shared validator immediately after `Size` so `operations.py` and `records.py` can import the same rule. Keep `Size` itself unchanged.

```python
@dataclass(frozen=True, kw_only=True)
class MirrorVideoPolicy:
    max_size: Size | None = None

    def __post_init__(self) -> None:
        if self.max_size is not None and type(self.max_size) is not Size:
            raise TypeError("mirror maximum must be a Size or None")
        if self.max_size is not None and (
            self.max_size.width % 2 or self.max_size.height % 2
        ):
            raise ValueError("mirror maximum dimensions must be even")


def _validate_mirror_size(name: str, value: object) -> None:
    if value is None:
        return
    if type(value) is not Size:
        raise TypeError(f"{name} must be a Size or None")
    if value.width % 2 or value.height % 2:
        raise ValueError(f"{name} dimensions must be even")
```

Add `video_size` to `StreamHandle`, `mirror_video_size` to `SessionSnapshot`, and the two relay fields. Validate the new values in each owning dataclass. Do not add either field to `StartRequest`, `SavedReceiver`, `ResolutionDecision`, or `ReceiverCapabilities`.

### Step 3: Run the focused tests and inspect the contract

Run the same command with a fresh basetemp.

Expected result: PASS for the new tests and all existing domain tests. Confirm that the generic `Size` tests still accept odd dimensions and that `StartRequest` has no policy field.

### Step 4: Commit

```bash
git add src/airplay_linux/domain/resources.py src/airplay_linux/domain/operations.py src/airplay_linux/domain/records.py src/airplay_linux/domain/relay.py tests/domain/test_contracts.py tests/domain/test_credential_relay.py
git commit -m "feat(domain): add mirror video policy and transient size evidence"
```

## Task 2: Install CLI parsing and immutable manager policy composition

**Implementer tier:** Advanced

**Lane/category:** Application configuration / composition

**Dependencies:** Task 1

**Files:**

- Modify: `src/airplay_linux/app.py:17-59`
- Modify: `src/airplay_linux/runtime.py:274-325,483-738,843-920`
- Modify: `src/airplay_linux/session/engine.py:125-145`
- Test: `tests/app/test_composition.py`
- Test: `tests/app/test_runtime_regressions.py`

**Interfaces:**

- Consumes: `MirrorVideoPolicy` from Task 1.
- Produces: `_parse_mirror_max_resolution(value: str) -> MirrorVideoPolicy` in `app.py`.
- Produces: `RuntimeConfig.mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()`.
- Produces: `ManagerDeps.mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()` with exact-type validation and frozen dependency identity.
- Produces: `_roots(args) -> RuntimeConfig` that maps `args.mirror_max_resolution` into `RuntimeConfig.mirror_video_policy`.
- Produces: `_compose_production(config: RuntimeConfig, *, process: ProcessPort | None = None) -> _ProductionGraph` and the injected-dependency branch of `build_runtime` installing config policy before manager, persistence, and startup recovery construction.

### Step 1: Add red tests for the CLI and composition branches

Add these tests to `tests/app/test_composition.py` and `tests/app/test_runtime_regressions.py`.

```python
from dataclasses import replace
from pathlib import Path

import pytest

from airplay_linux.app import parse_args, _roots
from airplay_linux.domain.resources import MirrorVideoPolicy, Size
from airplay_linux.runtime import RuntimeConfig, build_runtime
from airplay_linux.session.testing import SessionRig


def test_mirror_max_resolution_cli_parses_policy(tmp_path: Path):
    omitted = parse_args(["--state-root", str(tmp_path / "state"), "--runtime-root", str(tmp_path / "run")])
    assert _roots(omitted).mirror_video_policy == MirrorVideoPolicy()
    args = parse_args([
        "--mirror-max-resolution", "0001920x001080",
        "--state-root", str(tmp_path / "state"), "--runtime-root", str(tmp_path / "run"),
    ])
    assert args.mirror_max_resolution == MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    assert _roots(args).mirror_video_policy.max_size == Size(width=1920, height=1080)


@pytest.mark.parametrize("value", [
    "auto", "1920X1080", "1920*1080", "+1920x1080", "1920x+1080",
    "1920.0x1080", "1e3x1080", "1_920x1080", "١٩٢٠x١٠٨٠",
    "1920", "x1080", "1920x", "1920x1080x720", "0x1080", "1921x1080",
    "000000000000000000001920x1080",
    "00000000000000001920x1080", "1920x00000000000000001080",
])
def test_mirror_max_resolution_cli_rejects_before_composition(value, capsys):
    with pytest.raises(SystemExit) as raised:
        parse_args(["--mirror-max-resolution", value])
    assert raised.value.code == 2
    assert "mirror maximum resolution must be WIDTHxHEIGHT with even dimensions from 2 to 16384" in capsys.readouterr().err


@pytest.mark.parametrize("value", [
    "00000000000000001920x1080",
    "1920x00000000000000001080",
])
def test_mirror_max_resolution_cli_rejects_each_exact_20_digit_operand(value):
    with pytest.raises(SystemExit) as raised:
        parse_args(["--mirror-max-resolution", value])
    assert raised.value.code == 2


def test_mirror_max_resolution_cli_accepts_a_19_digit_zero_padded_operand():
    args = parse_args(["--mirror-max-resolution", "0000000000000001920x1080"])
    assert args.mirror_max_resolution == MirrorVideoPolicy(max_size=Size(width=1920, height=1080))


@pytest.mark.asyncio
async def test_runtime_config_installs_mirror_policy_in_all_dependency_branches(tmp_path, monkeypatch):
    from airplay_linux import runtime as composition
    from airplay_linux.diagnostics import diagnostic
    from airplay_linux.policy.capabilities import EnvironmentProbe
    from airplay_linux.domain.ports import CommandOutput
    from airplay_linux.domain.resources import Err, ErrorCode, Ok

    class NoBackendProcess:
        def __init__(self):
            self.calls = []

        async def run(self, spec, timeout, stdin=None):
            self.calls.append((spec, timeout, stdin))
            return Ok(value=CommandOutput(exit_code=1, stdout=b"", stderr=b""))

    rig = SessionRig()
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    config = RuntimeConfig(
        state_root=tmp_path / "injected-state", runtime_root=tmp_path / "injected-run", live=False,
        mirror_video_policy=policy,
    )
    injected = await build_runtime(config, {"deps": replace(
        rig.deps, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1280, height=720)),
    )})
    assert isinstance(injected, Ok)
    injected_runtime = injected.value
    assert injected_runtime.deps.mirror_video_policy == policy
    assert injected_runtime.manager.deps is injected_runtime.deps
    assert injected_runtime.startup_recovery.deps is injected_runtime.deps
    assert injected_runtime.persistence.manager is injected_runtime.manager

    async def unavailable_backend(_process):
        return Err(error=diagnostic(ErrorCode.dependency_missing))

    async def checked_environment(_probe):
        return rig.deps.capabilities()

    monkeypatch.setattr(composition, "probe_backend", unavailable_backend)
    monkeypatch.setattr(EnvironmentProbe, "check", checked_environment)
    process = NoBackendProcess()
    production = await build_runtime(config, {"process": process})
    assert isinstance(production, Ok)
    production_runtime = production.value
    assert production_runtime.deps.mirror_video_policy == policy
    assert production_runtime.manager.deps is production_runtime.deps
    assert production_runtime.startup_recovery.deps is production_runtime.deps
    assert production_runtime.persistence.manager is production_runtime.manager
    assert process.calls == []
    await injected_runtime.shutdown()
    await production_runtime.shutdown()
```

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/app/test_composition.py tests/app/test_runtime_regressions.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t2-red-XXXXXX)"`

Expected result: FAIL because the option and dependency field are absent.

Add this exact regression to `tests/app/test_runtime_regressions.py` so policy authority stays at application scope.

```python
from dataclasses import fields

from airplay_linux.domain.records import SavedReceiver
from airplay_linux.domain.resources import MirrorVideoPolicy, Mode, StartRequest


def test_mirror_video_policy_never_enters_start_request_or_preferences():
    assert "mirror_video_policy" not in {field.name for field in fields(StartRequest)}
    assert "mirror_video_size" not in {field.name for field in fields(StartRequest)}
    assert "mirror_video_policy" not in {field.name for field in fields(SavedReceiver)}
    assert "mirror_video_size" not in {field.name for field in fields(SavedReceiver)}
    with pytest.raises(TypeError):
        StartRequest(mode=Mode.MIRROR, mirror_video_policy=MirrorVideoPolicy())
```

The existing composed-manager and presenter tests remain the production-path proof. The test above proves that neither a command nor a durable preference record can carry a per-receiver override.

### Step 2: Implement the fixed parser and composition precedence

Use one fixed diagnostic and validate the digit grammar before integer conversion. The converter must reject operands with 20 or more ASCII digits and accept leading zeroes only when the resulting even value is within bounds.

```python
_MIRROR_MAXIMUM_ERROR = (
    "mirror maximum resolution must be WIDTHxHEIGHT with even dimensions from 2 to 16384"
)


def _parse_mirror_max_resolution(value: str) -> MirrorVideoPolicy:
    if type(value) is not str:
        raise argparse.ArgumentTypeError(_MIRROR_MAXIMUM_ERROR)
    parts = value.split("x")
    if len(parts) != 2 or any(
        not part or len(part) > 19 or not part.isascii() or not part.isdecimal()
        for part in parts
    ):
        raise argparse.ArgumentTypeError(_MIRROR_MAXIMUM_ERROR)
    try:
        width, height = (int(part, 10) for part in parts)
        policy = MirrorVideoPolicy(max_size=Size(width=width, height=height))
    except (TypeError, ValueError, OverflowError):
        raise argparse.ArgumentTypeError(_MIRROR_MAXIMUM_ERROR) from None
    return policy
```

Register `--mirror-max-resolution` with `dest="mirror_max_resolution"`, `type=_parse_mirror_max_resolution`, `default=MirrorVideoPolicy()`, and help text exactly `maximum encoded Mirror canvas WIDTHxHEIGHT for every Mirror session in this instance (default: receiver negotiation)`. Add `mirror_video_policy` to `RuntimeConfig` and `ManagerDeps`. In `build_runtime`, replace an injected dependency bundle only when its policy differs from `config.mirror_video_policy`, so the existing default dependency identity test remains valid while config wins over a conflicting injected value.

### Step 3: Verify read-only parsing and composition order

Run the focused command again. Also run:

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/app/test_composition.py tests/app/test_runtime_regressions.py tests/runtime/test_capability_report.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t2-green-XXXXXX)"
```

Confirm invalid parsing raises before `_run_guarded`, runtime composition, the instance lock, or process calls. Confirm `--diagnostics` and `--check-environment` still parse the option without starting a session.

### Step 4: Commit

```bash
git add src/airplay_linux/app.py src/airplay_linux/runtime.py src/airplay_linux/session/engine.py tests/app/test_composition.py tests/app/test_runtime_regressions.py
git commit -m "feat(app): compose an instance-wide mirror video policy"
```

## Task 3: Migrate the transport port, fakes, and test doubles to the policy argument

**Implementer tier:** Advanced

**Lane/category:** Transport interface / test infrastructure

**Dependencies:** Task 1 and Task 2

**Files:**

- Modify: `src/airplay_linux/domain/ports.py:119-184`
- Modify: `src/airplay_linux/testing/adapters.py:362-535`
- Modify: `src/airplay_linux/transport/doubletake.py:749-752` (production signature only; capped behavior remains owned by Task 8)
- Modify: `tests/adapter_contracts/test_transport_contract.py`
- Modify: `tests/integration/test_lifecycle_matrix.py`
- Modify: `tests/session/virtual_scenarios.py`
- Modify: `tests/session/test_virtual_review_regressions.py`
- Modify: `tests/session/test_virtual_and_resolution.py`
- Modify: `tests/session/test_reconnect.py`
- Modify: `tests/ui_acceptance/test_matrix.py`
- Modify: `tests/ui_acceptance/test_multireceiver_flow.py`
- Test: `tests/testing/test_fakes.py`

**Interfaces:**

- Consumes: `MirrorVideoPolicy` and `StreamHandle.video_size` from Task 1.
- Produces: The exact `TransportPort.start_stream` signature below.
- Produces: `DoubleTakeTransport.start_stream` at `src/airplay_linux/transport/doubletake.py:749-752` with the same keyword-only default and unchanged auto behavior. Task 3 owns this production signature migration only. Capped payload construction, prompt snapshots, readiness, and cleanup remain Task 8 behavior.
- Produces: `FakeTransport.start_stream` recording `mirror_video_policy` in every journal call and preserving its existing scripted adoption, lease, stop, and event behavior.
- Produces: Updated local transport implementations in every listed test file with the same keyword-only default.

### Step 1: Pin the interface with a failing signature test

Add this contract assertion and the fake-recording assertion.

```python
import inspect
from uuid import UUID

import pytest

from airplay_linux.domain.operations import InstanceId, LeaseId, OperationContext, OperationId, StreamHandle
from airplay_linux.domain.ports import TransportPort
from airplay_linux.domain.resources import AudioPolicy, MirrorVideoPolicy, Ok, Size
from airplay_linux.session.testing import SessionRig
from airplay_linux.testing.builders import target


def test_transport_port_has_the_mirror_policy_keyword():
    signature = inspect.signature(TransportPort.start_stream)
    assert tuple(signature.parameters) == (
        "self", "target", "source", "audio_policy", "context",
        "initial_volume", "mirror_video_policy",
    )
    assert signature.parameters["mirror_video_policy"].kind is inspect.Parameter.KEYWORD_ONLY
    assert signature.parameters["mirror_video_policy"].default == MirrorVideoPolicy()
    assert signature.return_annotation == "Result[StreamHandle]"


@pytest.mark.asyncio
async def test_fake_transport_records_mirror_policy_and_optional_video_size():
    rig = SessionRig()
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    receiver = target()
    operation = OperationContext(
        operation_id=OperationId(UUID(int=1)),
        session_generation=1,
        endpoint_generation=receiver.endpoint_generation,
    )
    rig.transport.update_target(receiver, receiver.receiver_id)
    result = await rig.transport.start_stream(
        receiver, None, AudioPolicy(), operation,
        mirror_video_policy=policy,
    )
    assert isinstance(result, Ok)
    call = rig.transport.journal.calls("transport.start_stream")[-1]
    assert call["mirror_video_policy"] == {
        "max_size": {"width": 1920, "height": 1080},
    }
    assert result.value.video_size is None
```

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/testing/test_fakes.py tests/adapter_contracts/test_transport_contract.py tests/domain/test_contracts.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t3-red-XXXXXX)"`

Expected result: FAIL because the port and fake signatures do not accept the new keyword.

### Step 2: Update the protocol and all implementations

Use this exact shape in `TransportPort`, `DoubleTakeTransport`, `FakeTransport`, and each local test implementation.

Update the production `DoubleTakeTransport.start_stream` declaration at `src/airplay_linux/transport/doubletake.py:749-752` in this task by adding only the keyword-only `mirror_video_policy` parameter and its auto default. Do not add capped `ConnectPayload`, `RelayStartOptions`, readiness, prompt-snapshot, or cleanup behavior here. Task 8 consumes this already-migrated signature and owns those behaviors.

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
) -> Result[StreamHandle]:
    raise NotImplementedError
```

Import `MirrorVideoPolicy` directly from `airplay_linux.domain.resources`. Record the policy in `FakeTransport._record`, retain the existing default auto behavior, and leave scripted `StreamHandle` adoption untouched. Update every `async def start_stream` found by this read-only inventory command, including local classes in tests.

```bash
rg -n "async def start_stream" src tests
```

Do not add policy to `StartRequest` or to any fake receiver record.

### Step 3: Run the transport adapter suite

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/testing/test_fakes.py tests/adapter_contracts/test_transport_contract.py tests/integration/test_lifecycle_matrix.py tests/session/test_virtual_review_regressions.py tests/session/test_virtual_and_resolution.py tests/session/test_reconnect.py tests/ui_acceptance/test_matrix.py tests/ui_acceptance/test_multireceiver_flow.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t3-green-XXXXXX)"
```

Expected result: PASS with the existing auto behavior unchanged.

### Step 4: Commit

```bash
git add src/airplay_linux/domain/ports.py src/airplay_linux/testing/adapters.py src/airplay_linux/transport/doubletake.py tests/adapter_contracts/test_transport_contract.py tests/integration/test_lifecycle_matrix.py tests/session/virtual_scenarios.py tests/session/test_virtual_review_regressions.py tests/session/test_virtual_and_resolution.py tests/session/test_reconnect.py tests/ui_acceptance/test_matrix.py tests/ui_acceptance/test_multireceiver_flow.py tests/testing/test_fakes.py
git commit -m "refactor(transport): thread mirror policy through the port contract"
```

## Task 4: Propagate the manager policy through every lifecycle acquisition

**Implementer tier:** Capable

**Lane/category:** Session composition / acquisition authority

**Dependencies:** Task 3

**Files:**

- Modify: `src/airplay_linux/session/mirror.py:323-352`
- Modify: `src/airplay_linux/session/virtual.py:642-676`
- Modify: `src/airplay_linux/session/reconnect.py:313-355`
- Test: `tests/app/test_production_manager.py`
- Test: `tests/app/test_runtime_regressions.py`
- Test: `tests/session/test_reconnect.py`
- Test: `tests/session/test_virtual_and_resolution.py`
- Test: `tests/integration/test_lifecycle_matrix.py`
- Test: `tests/testing/test_fakes.py`

**Interfaces:**

- Consumes: `ManagerDeps.mirror_video_policy` from Task 2 and the policy-aware `TransportPort.start_stream` from Task 3.
- Produces: `MirrorLifecycle._begin_stream` passing `self.deps.mirror_video_policy` on every Mirror acquisition.
- Produces: The Mirror branch of `ReconnectLifecycle._begin_stream` passing the same manager policy after current-target and fresh-lease selection.
- Produces: `VirtualLifecycle._begin_stream` and the Virtual branch of `ReconnectLifecycle._begin_stream` passing `MirrorVideoPolicy()` explicitly.
- Produces: Policy retention through direct manager starts, selected-source and desktop capture, queued mode switches, audio decisions, pairing continuations, reconnect, endpoint replacement, and daemon recovery.

### Step 1: Add red propagation tests

Use the real `SessionRig` fakes and the production `compose_manager` API. Close the empty manager's subscriptions before rebinding the policy, following the pattern in `tests/session/virtual_scenarios.py::make_rig`.

```python
from dataclasses import replace

import pytest

from airplay_linux.domain.messages import Start
from airplay_linux.domain.resources import AudioPolicy, MirrorVideoPolicy, Size, StartRequest
from airplay_linux.runtime import compose_manager
from airplay_linux.session.testing import SessionRig
from airplay_linux.testing.builders import physical, target


def composed_rig(policy):
    rig = SessionRig()
    for subscription in rig.manager._subscriptions:
        subscription.close()
    rig.deps = replace(rig.deps, mirror_video_policy=policy)
    rig.manager = compose_manager(rig.deps)
    return rig


@pytest.mark.asyncio
async def test_composed_mirror_starts_keep_instance_video_policy():
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    rig = composed_rig(policy)
    destination = target()
    source = physical()
    rig.discovery.add_target(destination)
    rig.capture.add_physical(source)
    await rig.manager.dispatch(Start(
        receiver_id=destination.receiver_id,
        request=StartRequest(mode=Mode.MIRROR, source=source, audio=AudioPolicy(enabled=False)),
    ))
    await rig.settle()
    call = rig.transport.journal.calls("transport.start_stream")[-1]
    assert call["mirror_video_policy"] == {"max_size": {"width": 1920, "height": 1080}}
```

`test_composed_mirror_starts_keep_instance_video_policy` must also cover the continuation paths in the approved inventory. Use one fresh `composed_rig(policy)` per subcase. For a queued mode switch, first call `start_virtual` with a valid `ResolutionDecision`, then dispatch `ConfirmSwitch(receiver_id=destination.receiver_id, confirmed=True, request=StartRequest(mode=Mode.MIRROR, source=physical()))`. For audio decisions, queue `Err(error=diagnostic(ErrorCode.audio_unavailable))` on `rig.audio.check`, dispatch a Mirror `Start`, then queue `Ok(value=None)` and dispatch `RetryAudio` or `StartVideoOnly`. For selected-source capture, pass `physical("HDMI-1")` in `StartRequest`. For desktop capture, pass `source=None` with audio disabled. Use one fresh `composed_rig(policy)` per subcase. After each completion, inspect `rig.transport.journal.calls("transport.start_stream")` and assert the exact redacted mapping `{"max_size": {"width": 1920, "height": 1080}}`. The journal stores the context as a mapping, and `context["operation_id"]` and `context["transport_lease_id"]` are the UUID values used by the assertions.

```python
from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.messages import ConfirmSwitch, RetryAudio, StartVideoOnly
from airplay_linux.domain.resources import (
    AudioPolicy, Err, ErrorCode, MirrorVideoPolicy, Mode, Ok, ResolutionDecision,
    ResolutionEvidence, Size, StartRequest,
)


def virtual_decision(destination):
    return ResolutionDecision(
        size=Size(width=1920, height=1080), source="user",
        evidence=ResolutionEvidence(
            origin="picker", reliable=True, receiver_id=destination.receiver_id,
            endpoint_fingerprint=destination.endpoint_fingerprint,
        ),
    )


async def start_virtual_composed(rig, destination):
    rig.discovery.add_target(destination)
    await rig.manager.dispatch(Start(
        receiver_id=destination.receiver_id,
        request=StartRequest(mode=Mode.VIRTUAL, resolution=virtual_decision(destination)),
    ))
    await rig.settle()
```

For a queued mode switch, use the task-local `start_virtual_composed(rig, destination)`, then dispatch `ConfirmSwitch(receiver_id=destination.receiver_id, confirmed=True, request=StartRequest(mode=Mode.MIRROR, source=physical()))`. For audio decisions, queue `Err(error=diagnostic(ErrorCode.audio_unavailable))` on `rig.audio.check`, dispatch a Mirror `Start`, then queue `Ok(value=None)` and dispatch `RetryAudio` or `StartVideoOnly`. For selected-source capture, create `source = physical("HDMI-1")`, call `rig.capture.add_physical(source)`, and pass `source` in `StartRequest`. For desktop capture, pass `source=None` with audio disabled. Use one fresh `composed_rig(policy)` per subcase. After each completion, inspect `rig.transport.journal.calls("transport.start_stream")` and assert the exact mapping `{"max_size": {"width": 1920, "height": 1080}}`. The journal stores context as a mapping, and the `operation_id` and `transport_lease_id` values are accessed with those string keys.

Add the exact regression `tests/session/test_virtual_and_resolution.py::test_virtual_acquisitions_always_use_auto_mirror_policy` in its owning file. Use the existing `SessionRig`, `virtual_handlers`, `start_virtual`, and `settle` helpers from that module.

```python
@pytest.mark.asyncio
async def test_virtual_acquisitions_always_use_auto_mirror_policy():
    rig = SessionRig()
    for subscription in rig.manager._subscriptions:
        subscription.close()
    rig.deps = replace(
        rig.deps,
        mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    rig.manager = SessionManager(rig.deps, virtual_handlers(rig.deps))
    before = await start_virtual(rig)
    first = rig.transport.journal.calls("transport.start_stream")[-1]
    assert first["mirror_video_policy"] == {"max_size": None}
    rig.transport.emit(stream_event(rig, TransportEventKind.failed))
    await settle(rig)
    await rig.manager.dispatch(Retry(receiver_id=before.receiver_id))
    await settle(rig)
    retry = rig.transport.journal.calls("transport.start_stream")[-1]
    assert retry["mirror_video_policy"] == {"max_size": None}
    assert retry["context"]["operation_id"] != first["context"]["operation_id"]
    assert retry["context"]["transport_lease_id"] != first["context"]["transport_lease_id"]
```

Extend the exact Virtual policy regression with initial Start, a failed-stream Retry, confirmed mode switch, and Virtual reconfiguration subcases. In every subcase assert the actual `FakeTransport` call record uses auto. Keep the existing Virtual remembered-resolution and owned-output assertions in the same test module.

Extend the existing `recovery_rig(*, transport=None, restart=None, volume=False)` helper in `tests/session/test_reconnect.py` with `mirror_video_policy: MirrorVideoPolicy | None = None`. Add imports for `MirrorVideoPolicy` and `Size` from `airplay_linux.domain.resources`, `InstanceId` from `airplay_linux.domain.operations`, and `UUID` from `uuid`. Apply `replace(rig.deps, mirror_video_policy=mirror_video_policy)` before `compose_reconnect_handlers` when a non-`None` policy is supplied.

Add the exact test `test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts` with `@pytest.mark.parametrize("replacement", ["same_address_endpoint_generation", "daemon_instance"], ids=["endpoint-generation", "daemon-instance"])`. Build `rig = recovery_rig(mirror_video_policy=policy)`, call `start_session(rig, mode=Mode.MIRROR, audio=False)`, and save `first = starts(rig)[0]`. Emit `network_lost` for the endpoint case or `daemon_exit` for the daemon case, then `await settle(rig)`. For endpoint replacement, add `target(generation=2)` to `rig.discovery` before `await advance_retry(rig)`. For daemon replacement, set `rig.transport.daemon_instance_uuid = InstanceId(UUID(int=10))` before retry. Read `second = starts(rig)[1]` and assert its policy mapping is `{"max_size": {"width": 1920, "height": 1080}}`, its mapped `context["operation_id"]` and `context["transport_lease_id"]` differ from the first call, and its handle/stream uses the replacement endpoint generation or daemon instance. Use the existing `starts`, `recovery_rig`, `start_session`, `stream_event`, `settle`, and `advance_retry` APIs from that test file.

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/app/test_production_manager.py tests/app/test_runtime_regressions.py tests/session/test_reconnect.py tests/session/test_virtual_and_resolution.py tests/integration/test_lifecycle_matrix.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t4-red-XXXXXX)"`

Expected result: the new calls fail or record the default because the lifecycle sites have not forwarded the policy.

### Step 2: Implement each acquisition site

Capture the policy before launching an effect and close over it through the existing nested async work. Use this pattern for Mirror.

```python
mirror_video_policy = self.deps.mirror_video_policy
ctx.launch(
    Route.mirror,
    "transport_start",
    context,
    lambda target=target, source=source, policy=policy, context=context,
           initial=initial, mirror_video_policy=mirror_video_policy:
        self.deps.transport.start_stream(
            target, source, policy, context,
            initial_volume=initial,
            mirror_video_policy=mirror_video_policy,
        ),
    acquisition=True,
)
```

Use `MirrorVideoPolicy()` in `VirtualLifecycle._begin_stream`. In `ReconnectLifecycle._begin_stream`, preserve `policy = ctx.state.audio_policy` as the positional audio policy. Capture a separate `mirror_policy = self.deps.mirror_video_policy if ctx.state.mode is Mode.MIRROR else MirrorVideoPolicy()` after selecting the current target and fresh lease. Close over `mirror_policy` in the existing nested `async def start`, then pass `mirror_video_policy=mirror_policy` inside `_with_backend_events`. Never replace the audio-policy variable with a video policy. Do not reconstruct policy from saved requests, telemetry, or `StartRequest`.

### Step 3: Verify all continuation paths

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/app/test_production_manager.py tests/app/test_runtime_regressions.py tests/session/test_reconnect.py tests/session/test_virtual_and_resolution.py tests/integration/test_lifecycle_matrix.py tests/testing/test_fakes.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t4-green-XXXXXX)"
```

Confirm the composed manager and standalone Mirror lifecycle both pass, and that Virtual remembered-resolution and owned-output behavior remain unchanged.

### Step 4: Commit

```bash
git add src/airplay_linux/session/mirror.py src/airplay_linux/session/virtual.py src/airplay_linux/session/reconnect.py tests/app/test_production_manager.py tests/app/test_runtime_regressions.py tests/session/test_reconnect.py tests/session/test_virtual_and_resolution.py tests/integration/test_lifecycle_matrix.py tests/testing/test_fakes.py
git commit -m "feat(session): retain mirror policy across acquisition paths"
```

## Task 5: Add capability recognition and exact typed control mappings

**Implementer tier:** Capable

**Lane/category:** Python backend policy and control wire

**Dependencies:** Task 4

**Files:**

- Modify: `src/airplay_linux/backend/contract.py:45-155,825-1030,1160-1180`
- Modify: `src/airplay_linux/backend/control.py:1-240,390-705,1160-1305,1600-1640`
- Modify: `tests/backend/test_contract.py`
- Modify: `tests/backend/test_control.py`
- Modify: `tests/backend/test_credential_relay.py`
- Create: `tests/backend/target_resolution_fixture.py`
- Create: `tests/fixtures/backend/doubletake-ctl-0.5-target-resolution-help.txt`
- Create: `tests/fixtures/backend/doubletake-0.5-target-resolution-capabilities.txt`

**Interfaces:**

- Consumes: `MirrorVideoPolicy`, `Size`, `BackendFeatures`, `ConnectPayload`, and `CredentialPayload` from earlier tasks.
- Produces: `BackendFeatures.target_resolution: bool = False` with exact-boolean validation.
- Produces: `_RESOLUTION_CTL_COMMANDS`, `_TARGET_RESOLUTION_TOKEN = "target-resolution"`, and exact third-table recognition.
- Produces: `ConnectPayload.max_resolution: Size | None` and `ConnectPayload.attempt_id: str | None`.
- Produces: `CredentialPayload.max_resolution: Size | None` and `CredentialPayload.attempt_id: str | None`.
- Produces: `DisconnectPayload(attempt_id: str | None = None, resolution_failure_ack: bool = False)` as a frozen keyword-only payload.
- Produces: `DisconnectOutcome = Literal["active_stopped", "failure_acknowledged", "already_retired", "attempt_mismatch"]` and `DisconnectReply(target: str, attempt_id: str, outcome: DisconnectOutcome)`.
- Produces: `PublishedDoubletakeProfile.try_argv` mappings with target first, fixed option order, exact credential redaction, and capability refusal before any process or ownership I/O.

### Step 1: Add recognition and argv red tests

In `tests/backend/test_control.py`, import `features_from_help` and `BackendFeatures` from `airplay_linux.backend.contract`, plus `ConnectPayload`, `CredentialPayload`, `DisconnectPayload`, `BackendOperation`, and `PublishedDoubletakeProfile` from `airplay_linux.backend.control`; import `Size`, `VolumeLevel`, `AudioPolicy`, `Err`, `ErrorCode`, and `Ok` from domain resources. In `tests/backend/test_contract.py`, import `features_from_help` and the shared `load_target_resolution_help` loader. In `tests/backend/test_credential_relay.py`, import the same shared loader and use it in the existing relay profile fixture.


```text
Usage: doubletake-ctl [-socket path] <command> [args]

Commands:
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

Flags:
  -socket path                        Override daemon socket path (default: /run/user/1000/doubletake.sock)
```

Write the token file as these one-per-line UTF-8 values.

```text
capabilities-v1
status-source
status-source-complete
target-volume
target-resolution
```

Create `tests/backend/target_resolution_fixture.py` with the one shared loader below. `tests/backend/test_contract.py`, `tests/backend/test_control.py`, and `tests/backend/test_credential_relay.py` import this exact function, so positive recognition, composition, relay, and missing-token cases all consume the same ten-command and five-token fixture bytes.

```python
from pathlib import Path

_FIXTURES = Path(__file__).parents[1] / "fixtures" / "backend"


def load_target_resolution_help() -> tuple[str, str, frozenset[str]]:
    sender = (_FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    ctl = (_FIXTURES / "doubletake-ctl-0.5-target-resolution-help.txt").read_text()
    tokens = frozenset(
        (_FIXTURES / "doubletake-0.5-target-resolution-capabilities.txt")
        .read_text().splitlines()
    )
    return sender, ctl, tokens
```
In `tests/backend/test_control.py`, import `load_target_resolution_help` from `target_resolution_fixture.py` and define this local profile constructor used by control and relay composition tests.

```python
def resolution_profile():
    sender, ctl, tokens = load_target_resolution_help()
    return PublishedDoubletakeProfile(
        socket_path="/run/private/control.sock",
        features=features_from_help(sender, ctl, advertised=tokens),
    )
```

In `tests/backend/test_contract.py`, import the same loader and define the test locally so it does not depend on a fixture declared in another module.

```python
def test_target_resolution_third_table_and_token_matrix():
    sender, ctl, tokens = load_target_resolution_help()
    features = features_from_help(sender, ctl, advertised=tokens)
    assert features.target_resolution is True
    assert features.target_volume is True
    assert features.source_reporting is True
    assert features.credential_relay is True
    assert features.profile == "doubletake-0.5+source"
    no_resolution_token = features_from_help(
        sender, ctl, advertised=tokens - {"target-resolution"},
    )
    assert no_resolution_token.profile == "doubletake-0.5+source"
    assert no_resolution_token.target_resolution is False
    assert no_resolution_token.target_volume is True
    assert no_resolution_token.credential_relay is True
    assert no_resolution_token.source_reporting is True
    assert no_resolution_token.source_reporting_complete is True
    for removed in ({"target-volume"}, {"status-source"}, {"capabilities-v1"}):
        reduced = features_from_help(sender, ctl, advertised=tokens - removed)
        assert reduced.target_resolution is False
        assert reduced.profile == "doubletake-unknown"
    without_completeness = features_from_help(
        sender, ctl, advertised=tokens - {"status-source-complete"},
    )
    assert without_completeness.target_resolution is True
    assert without_completeness.target_volume is True
    assert without_completeness.credential_relay is True
```



```python
def test_resolution_connect_and_disconnect_argv_are_exact():
    profile = resolution_profile()
    payload = ConnectPayload(
        audio=AudioPolicy(enabled=True), initial_volume=VolumeLevel(value=30),
        max_resolution=Size(width=1920, height=1080),
        attempt_id="00000000-0000-4000-8000-000000000001",
    )
    command = profile.argv(BackendOperation.connect, target(), payload)
    assert command.argv == (
        "doubletake-ctl", "-socket", profile.socket_path, "connect", "192.0.2.10",
        "--audio", "on", "--volume", "30", "--max-resolution", "1920x1080",
        "--attempt-id", "00000000-0000-4000-8000-000000000001",
    )
    ack = profile.argv(
        BackendOperation.disconnect, target(), DisconnectPayload(
            attempt_id="00000000-0000-4000-8000-000000000001",
            resolution_failure_ack=True,
        ),
    )
    assert ack.argv == (
        "doubletake-ctl", "-socket", profile.socket_path, "disconnect", "192.0.2.10",
        "--attempt-id", "00000000-0000-4000-8000-000000000001",
        "--resolution-failure-ack",
    )
    assert command.secret_indices == () and ack.secret_indices == ()
```

Add this explicit no-I/O test case. The safe canned output means a broken feature gate returns a normal typed negative reply and lets the `process.calls == []` assertion expose the regression instead of raising `IndexError` on an empty fake queue.

```python
@pytest.mark.asyncio
async def test_resolution_options_refuse_before_any_io_without_capability():
    base = resolution_profile()
    features = replace(base.features, target_resolution=False)
    process = _Process([output(
        '{"ok":false,"state":"idle","has_audio":false,"audio_muted":false}',
        exit_code=1,
    )])
    control = PublishedDoubletakeControl(process, replace(base, features=features))
    payload = ConnectPayload(
        max_resolution=Size(width=1920, height=1080),
        attempt_id="00000000-0000-4000-8000-000000000001",
    )
    result = await control.request(
        BackendOperation.connect, target(), payload, context(),
        dispatch_fence=_open_fence,
    )
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.unsupported_operation
    assert process.calls == []
```


For the derived-capability retention case, add this test to `tests/backend/test_control.py`, where `resolution_profile()` is defined. It calls the real composer with actual feature data and a local evidence stub.

```python
def test_target_resolution_survives_composition_capability_derivation():
    from types import SimpleNamespace
    from airplay_linux.backend.contract import CredentialProofVerdict
    from airplay_linux.runtime import derive_composition_capabilities

    class Launcher:
        production_graph = True
        def available(self):
            return True

    features = resolution_profile().features
    proof = CredentialProofVerdict(
        service_leg="passed", backend_positive_leg="passed",
        backend_negative_leg="passed", failure=None,
    )
    derived = derive_composition_capabilities(
        features, Launcher(), proof,
        SimpleNamespace(physical_inventory_available=True), None,
    )
    assert derived.target_resolution is True
    assert derived.target_volume is True
    assert derived.owned_daemon_control is True
    assert derived.physical_source is True
    assert derived.keyring is True

    class UnavailableLauncher:
        production_graph = False
        def available(self):
            return False

    denied = derive_composition_capabilities(
        features, UnavailableLauncher(), proof,
        SimpleNamespace(physical_inventory_available=True), None,
    )
    assert denied.target_resolution is True
    assert denied.owned_daemon_control is False
```

Add this unparameterized exact node to `tests/backend/test_control.py`. The loop keeps its collected node ID stable and each stage owns its own process/authority fixture.

```python
@pytest.mark.asyncio
async def test_resolution_mutations_preserve_dispatch_and_daemon_authority_fences():
    stages = ("missing_authority", "missing_fence", "stale_target", "rejected_owner",
              "changed_owner", "late_owner", "valid")
    for stage in stages:
        proof = OwnershipProof(
            kind="evidence", daemon=ProcessIdentity(pid=300, start_ticks=3),
            socket_entry=(1, 2), generation=1, handshake=None,
        )
        calls = []
        current = True

        class Authority:
            def allows(self, operation):
                return True

            async def authorize(self, record, operation, receiver, fence):
                nonlocal current
                calls.append("authorize")
                if stage == "rejected_owner":
                    return Err(error=diagnostic(ErrorCode.ownership_mismatch))
                if stage == "stale_target":
                    current = False
                return Ok(value=proof)

            async def prove(self, record):
                calls.append("prove")
                return Ok(value=replace(proof, generation=2) if stage == "changed_owner" else proof)

            async def confirm(self, record, original):
                calls.append("confirm")
                assert original == proof
                if stage == "late_owner":
                    return Err(error=diagnostic(ErrorCode.ownership_mismatch))
                return Ok(value=None)

        process = _Process([output(
            '{"ok":true,"state":"connecting","device":"192.0.2.10",'
            '"has_audio":false,"audio_muted":false}',
        )])
        profile = resolution_profile()
        profile = replace(profile, features=replace(profile.features, owned_daemon_control=True))
        control = PublishedDoubletakeControl(
            process, profile, record=object(),
            authority=None if stage == "missing_authority" else Authority(),
        )

        def fence():
            calls.append("fence")
            return Ok(value=None) if current else Err(error=diagnostic(ErrorCode.stale_target))

        result = await control.request(
            BackendOperation.connect, target(),
            ConnectPayload(max_resolution=Size(width=1920, height=1080),
                           attempt_id="00000000-0000-4000-8000-000000000001"),
            context(), dispatch_fence=None if stage == "missing_fence" else fence,
        )
        if stage == "valid":
            assert isinstance(result, Ok)
        else:
            expected = {
                "missing_authority": ErrorCode.dependency_incompatible,
                "missing_fence": ErrorCode.dependency_incompatible,
                "stale_target": ErrorCode.stale_target,
                "rejected_owner": ErrorCode.ownership_mismatch,
                "changed_owner": ErrorCode.stale_event,
                "late_owner": ErrorCode.ownership_mismatch,
            }[stage]
            assert isinstance(result, Err)
            assert result.error.code is expected
        assert len(process.calls) == (1 if stage in {"valid", "late_owner"} else 0)
        if stage in {"missing_authority", "missing_fence"}:
            assert calls == []
        if stage in {"valid", "late_owner"}:
            assert calls == ["authorize", "prove", "fence", "confirm"]
```

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t5-red-XXXXXX)"`

Expected result: FAIL because no third table, capability boolean, new payload fields, or argv branch exists.

Add `test_target_resolution_requires_exact_rows_and_own_scope`, `test_target_resolution_keeps_historical_profile_recognition`, `test_relay_recognizes_resolution_table_without_promoting_authority`, `test_resolution_payloads_reject_invalid_types_and_correlations`, `test_resolution_credential_argv_keeps_secret_last_and_redaction_exact`, `test_resolution_credential_refusal_keeps_dispatch_classification`, and the exact authority-boundary test `test_resolution_mutations_preserve_dispatch_and_daemon_authority_fences`.


Keep `test_volume_unknown_tokens_grant_nothing_and_legacy_omission_stays_false` and `test_volume_surface_requires_no_new_profile_or_sender_flags` in `tests/backend/test_contract.py` unchanged and include them in the Task 5 green suite. They pin historical-token behavior independently of the new-table rules.

### Step 2: Implement the closed recognition matrix

Add the exact control table beside `_VOLUME_CTL_COMMANDS`.

```python
_RESOLUTION_CTL_COMMANDS: Final[dict[str, str]] = {
    **_VOLUME_CTL_COMMANDS,
    "connect": "[target] [--audio on|off] [--volume <0-100>] [--max-resolution WIDTHxHEIGHT] [--attempt-id OPAQUE-ID] [PIN-or-password]",
    "disconnect": "[target] [--attempt-id OPAQUE-ID] [--resolution-failure-ack]",
}
_TARGET_RESOLUTION_TOKEN: Final[str] = "target-resolution"
```

The third table has a base token set and one independent resolution token. The base set is exactly `{"capabilities-v1", "status-source", "target-volume"}`. The only additional accepted tokens are `status-source-complete` and optional `target-resolution`. Recognize the exact ten-row table when the base set is present. Set `target_resolution=True` only when that table, sender flag surface, base set, and `target-resolution` token all match. If only the optional resolution token is absent, preserve profile recognition, source reporting, volume, credential relay, and the historical auto argv, while refusing capped operations. An old table advertising `target-resolution` retains its historical recognition result and never enables capped operations. A missing original base token, unknown extra token on the third table, or changed third-table signature/summary refuses that surface.

Add this exact base-token definition beside the table.

```python
_RESOLUTION_BASE_TOKENS: Final[frozenset[str]] = frozenset({
    "capabilities-v1", "status-source", "target-volume",
})
_RESOLUTION_OPTIONAL_TOKENS: Final[frozenset[str]] = frozenset({
    "status-source-complete", "target-resolution",
})
_RESOLUTION_ALLOWED_TOKENS = _RESOLUTION_BASE_TOKENS | _RESOLUTION_OPTIONAL_TOKENS
```

The third-table summary map is closed and is compared in full before admitting `resolution_surface`.

```python
_RESOLUTION_CTL_SUMMARIES: Final[dict[str, str]] = {
    "status": "Show daemon state and all active streams",
    "discover": "Discover AirPlay devices on the network",
    "devices": "List cached discovered devices",
    "connect": "Start mirroring (to target IP, or first free device)",
    "volume": "Set mirrored audio level (all streams, or only the given IP)",
    "audio": "Close mirrored audio (all streams, or only the given IP)",
    "pin": "Submit pairing credentials for a waiting device",
    "disconnect": "Stop mirroring (all streams, or only the given IP)",
    "mute": "Mute mirrored audio (all streams, or only the given IP)",
    "unmute": "Unmute mirrored audio (all streams, or only the given IP)",
}
```

In `features_from_help`, compute `resolution_summaries_match = ctl_commands is not None and {name: row.summary for name, row in ctl_commands.items()} == _RESOLUTION_CTL_SUMMARIES` and include it in `resolution_surface`. The new disconnect scope branch accepts exactly `_RESOLUTION_CTL_COMMANDS["disconnect"]` and its own affirmative summary. Mute, unmute, volume, and audio retain their individual scope checks. Keep both sender flag sets accepted and preserve the existing profile chosen from those flags.

Add this derivation block inside `features_from_help` before constructing `BackendFeatures`. The base tokens admit the recognized third surface. The optional resolution token controls only capped starts.

```python
advertised_tokens = set(advertised)
resolution_table = signatures == _RESOLUTION_CTL_COMMANDS
resolution_base_complete = _RESOLUTION_BASE_TOKENS <= advertised_tokens
resolution_tokens_known = advertised_tokens <= _RESOLUTION_ALLOWED_TOKENS
resolution_surface = (
    resolution_table
    and sender_flags in (_PINNED_050_SENDER_FLAGS, _PINNED_050_SOURCE_SENDER_FLAGS)
    and connect_scope_proven
    and resolution_summaries_match
    and resolution_base_complete
    and resolution_tokens_known
)
target_resolution = resolution_surface and _TARGET_RESOLUTION_TOKEN in advertised_tokens
```

Include `resolution_surface` as an accepted exact surface in `verified` and `_credential_relay_proven`. Include it in the existing target-volume derivation because its exact table contains the volume/audio rows and its required base contains `target-volume`. Keep `source_reporting` and `source_reporting_complete` tied to their existing public source evidence. For a recognized third table with the resolution token removed, return the same source profile and relay/volume booleans with `target_resolution=False`. For a missing base member or an unknown token, `resolution_surface` is false and the existing unknown-table refusal applies. For an old table carrying the new token, preserve the existing table-recognition result and set `target_resolution=False`.

Then emit resolution options only for `target_resolution=True` and retain auto argv when it is false. Add assertions for no-resolution-token auto argv exactly equal to the capped profile's no-cap argv, alongside the base token/volume/relay assertions.


Extend the token matrix test with a `ConnectPayload()` auto control. Compare the entire `argv` from the full-cap profile and the profile built from the same table without `target-resolution`; both equal exactly `("doubletake-ctl", "-socket", "/run/private/control.sock", "connect", "192.0.2.10")`. Also assert the no-token profile still accepts the existing volume connect and credential-relay argv, while a capped `ConnectPayload(max_resolution=Size(width=1920, height=1080), attempt_id="00000000-0000-4000-8000-000000000001")` returns `unsupported_operation` before any process or ownership call.


Add exact constructor and boundary validation for `ConnectPayload.max_resolution`, `CredentialPayload.max_resolution`, `attempt_id`, and `DisconnectPayload.resolution_failure_ack`. Reuse `MirrorVideoPolicy(max_size=value)` for maximum parity/type/bounds. A present attempt token has exact type `str` and matches ASCII `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. Initial connects admit both cap and ID or neither. Credential resume admits cap plus ID, or ID alone only for the transport's retained capped snapshot. The acknowledgement flag is an exact bool, rejects integer 0/1, and true requires an ID. `DisconnectPayload()` normalizes to legacy empty behavior. Include it in `BackendPayload` and both public/application profile admission inventories. Recheck forged objects in `try_argv` before any process, ownership, or registry I/O. Preserve credential-last redaction and existing public secret/source restrictions.

Validate each payload before branching. In `try_argv`, compute `has_resolution_options` from the typed maximum, attempt ID, or resolution acknowledgement flag, then use this exact guard before constructing the command:

```python
if has_resolution_options and not features.target_resolution:
    return _err(ErrorCode.unsupported_operation)
```

This check precedes target encoding and every adapter I/O path. Then emit `--audio`, `--volume`, `--max-resolution`, and `--attempt-id` in that order. Append the credential as the final argv element and derive `secret_indices=(len(argv)-1,)` after construction. The control adapter also refuses before `_run`, a credential runner, an ownership probe, or stream allocation. Keep target-only legacy disconnect unchanged.

### Step 3: Run focused control and capability verification

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py tests/adapter_contracts/test_transport_contract.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t5-green-XXXXXX)"
```

Inspect command journal and redacted argv assertions to ensure the credential index is 9 for cap-only relay and 13 when audio and volume are also present. Confirm no new public capability grants ownership, keyring, physical-source, or virtual-source authority.

### Step 4: Commit

```bash
git add src/airplay_linux/backend/contract.py src/airplay_linux/backend/control.py tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py tests/backend/target_resolution_fixture.py tests/fixtures/backend/doubletake-ctl-0.5-target-resolution-help.txt tests/fixtures/backend/doubletake-0.5-target-resolution-capabilities.txt
git commit -m "feat(backend): recognize target resolution and build typed commands"
```

## Task 6: Carry the fifth Go producer patch and its reproducible producer proof

**Implementer tier:** Capable

**Lane/category:** Carried backend producer / Go patch chain

**Dependencies:** Task 5

**Files:**

- Create: `vendor/doubletake/0005-target-resolution.patch`
- Modify: `tests/backend/test_carried_source_patch.py:184-712`
- Create: `tests/backend/test_carried_target_resolution_patch.py`
- Create: `tests/backend/carried_target_resolution_proof.py`
- Create: `tests/fixtures/backend/status-target-resolution-streaming.json`
- Create: `tests/fixtures/backend/status-target-resolution-failure.json`
- Create: `tests/fixtures/backend/disconnect-target-resolution-outcomes.json`

**Interfaces:**

- Consumes: the exact postimages of patches 0001 through 0004 and the measured upstream base `e18f85d07f74a3b9d49f448762d28f3b7feb3938`. This task repeats every request, response, wrapper, member allowlist, resume rule, and status authority used by the proof below, so it does not depend on Task 5 context.
- Produces: `vendor/doubletake/0005-target-resolution.patch`, applied after 0001 through 0004, with no changes to the four existing patch files.
- Produces: Go `airplay.VideoSize{Width int, Height int}`, `ValidateVideoSize(size VideoSize) error`, and `FitVideoSize(candidate VideoSize, maximum *VideoSize) (VideoSize, error)` using checked 64-bit arithmetic and `errors.Is(err, airplay.ErrResolutionUnsupported)`.
- Produces: exact Go wrappers `(*daemonclient.Client).ConnectWithOptions(target string, port int, pin string, audio *bool, volume *int, maximum *airplay.VideoSize, attemptID string) (*daemon.Response, error)` and `(*daemonclient.Client).DisconnectAttempt(target, attemptID string, resolutionFailureAck bool) (*daemon.Response, error)` while retaining the legacy omission-preserving wrappers.
- Produces: strict ctl/socket decoding, per-stream snapshots, distinct effective and actual encoded-size status, target-and-attempt failure records, exact disconnect outcomes, and daemon-lifetime completion evidence.
- Produces: `materialize_carried_resolution_proof(destination: Path, *, source_root: Path) -> Path` and `extract_go_declaration(source: str, prefix: str) -> str` in `tests/backend/carried_target_resolution_proof.py`. `source_root` is an explicit, persistent canonical source tree containing the pinned patch chain. The materializer reads only from that root, writes only beneath the caller's disposable destination, and records the resolved root in `source-root.txt` beneath that destination for the sequential-source control. It never derives patch inputs from a cached helper module's `__file__` after the caller has moved to another copied tree.
- Produces: `_resolution_postimages(*, source_root: Path) -> dict[str, str]` and `resolution_proof_files(sources: dict[str, str], *, source_root: Path) -> dict[str, str]`. Every patch or support-file read uses that explicit root, including when a helper module was imported from a deleted copied tree.
- Produces: `carried_target_resolution_traces(proof_root: Path | None = None, *, source_root: Path | None = None) -> tuple[dict[str, object], ...]`. With `proof_root`, it executes the already materialized package tree using the explicit persistent `source_root`; without it, the helper resolves the repository's current root once, creates, and removes a private temporary proof root.

### Step 1: Preserve patch provenance and write failing producer categories

Before editing the patch, add the chain-digest assertion and the new producer entry point.

```python
import hashlib
from pathlib import Path


PATCHES = Path(__file__).parents[2] / "vendor" / "doubletake"
EXPECTED_PATCHES = {
    "0001-capture-report-selected-source.patch": "622ecded534be335557b61332cd66d57cecfdea869abc00f5e58f6f75a84d687",
    "0002-status-report-selected-source.patch": "0927e2d24abf63f413441a3a291c545288eb09e7b3dca102d3f328bb4b764dc7",
    "0003-capability-tokens.patch": "482e7ec85940b35381686730ae248b491065bfc66d28ec449b62717e0d803567",
    "0004-target-volume.patch": "d5d3359c93fcaf408e7495053de029194c47c193b5e1bf1a33d2466eafaae5c5",
}


def patch_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def assert_legacy_patch_hashes():
    for name, digest in EXPECTED_PATCHES.items():
        assert patch_sha256(PATCHES / name) == digest, name


def test_target_resolution_patch_executes_carried_contract(tmp_path):
    assert_legacy_patch_hashes()
    assert (PATCHES / "0005-target-resolution.patch").is_file()
    traces = carried_target_resolution_traces()
    assert {item["trace"] for item in traces} >= {
        "fit_landscape", "fit_portrait", "fit_small_rejected", "fit_odd_candidate",
        "auto_identity_odd_candidate", "refresh_preserves_cap", "fallback_preserves_cap",
        "digest_preserves_cap", "active_stopped", "failure_acknowledged",
        "already_retired", "attempt_mismatch", "lost_reply_newer_attempt",
        "status_actual_size",
    }
    assert_legacy_patch_hashes()
```

Run the existing patch parser and the new test before the patch exists. Expected result is a hard failure naming the missing 0005 patch and the absent producer proof.

### Step 2: Implement the carried producer against the actual patch postimages

Build 0005 over the exact files changed by 0004. The patch must cover `cmd/doubletake-ctl/main.go`, `cmd/doubletake/main.go`, `internal/airplay/client.go`, `internal/airplay/mirror.go`, `internal/airplay/mirror_setup_test.go`, `internal/daemon/daemon.go`, and `internal/daemon/daemonclient/client.go`, plus producer tests needed for the new behavior.

Use this sizing contract in the carried source.

```go
type VideoSize struct {
    Width  int `json:"width"`
    Height int `json:"height"`
}

var ErrResolutionUnsupported = errors.New("resolution unsupported")

func ValidateVideoSize(size VideoSize) error {
    if size.Width < 2 || size.Height < 2 || size.Width > 16384 || size.Height > 16384 ||
        size.Width%2 != 0 || size.Height%2 != 0 {
        return errors.New("invalid configured video size")
    }
    return nil
}

func validateCandidateVideoSize(candidate VideoSize) error {
    // Receiver candidates are positive setup inputs and may exceed the
    // configured maximum's 16384 bound. Only the maximum and fitted output use
    // ValidateVideoSize's configured/output bounds.
    if candidate.Width < 1 || candidate.Height < 1 {
        return errors.New("candidate dimensions must be positive")
    }
    return nil
}

func checkedMulInt64(left, right int64) (int64, bool) {
    if left < 0 || right < 0 {
        return 0, false
    }
    if left != 0 && right > int64(^uint64(0)>>1)/left {
        return 0, false
    }
    return left * right, true
}

func FitVideoSize(candidate VideoSize, maximum *VideoSize) (VideoSize, error) {
    // Auto preserves the existing receiver/codec candidate byte-for-byte.
    // This return must precede either capped validation call.
    if maximum == nil {
        return candidate, nil
    }
    if err := validateCandidateVideoSize(candidate); err != nil {
        return VideoSize{}, fmt.Errorf("%w: candidate", ErrResolutionUnsupported)
    }
    if err := ValidateVideoSize(*maximum); err != nil {
        return VideoSize{}, fmt.Errorf("%w: maximum", ErrResolutionUnsupported)
    }
    candidateWidth, candidateHeight := int64(candidate.Width), int64(candidate.Height)
    maximumWidth, maximumHeight := int64(maximum.Width), int64(maximum.Height)
    widthRatioNumerator, widthRatioDenominator := maximumWidth, candidateWidth
    heightRatioNumerator, heightRatioDenominator := maximumHeight, candidateHeight
    widthProduct, widthProductOK := checkedMulInt64(widthRatioNumerator, heightRatioDenominator)
    heightProduct, heightProductOK := checkedMulInt64(heightRatioNumerator, widthRatioDenominator)
    if !widthProductOK || !heightProductOK {
        return VideoSize{}, fmt.Errorf("%w: candidate ratio overflow", ErrResolutionUnsupported)
    }
    scaleNumerator, scaleDenominator := int64(1), int64(1)
    if widthRatioNumerator < widthRatioDenominator || heightRatioNumerator < heightRatioDenominator {
        if widthProduct <= heightProduct {
            scaleNumerator, scaleDenominator = widthRatioNumerator, widthRatioDenominator
        } else {
            scaleNumerator, scaleDenominator = heightRatioNumerator, heightRatioDenominator
        }
    }
    scaledWidth, widthOK := checkedMulInt64(candidateWidth, scaleNumerator)
    scaledHeight, heightOK := checkedMulInt64(candidateHeight, scaleNumerator)
    if !widthOK || !heightOK {
        return VideoSize{}, fmt.Errorf("%w: fitted arithmetic overflow", ErrResolutionUnsupported)
    }
    width := 2 * int((scaledWidth/scaleDenominator)/2)
    height := 2 * int((scaledHeight/scaleDenominator)/2)
    fitted := VideoSize{Width: width, Height: height}
    if width < 2 || height < 2 || width > maximum.Width || height > maximum.Height {
        return VideoSize{}, fmt.Errorf("%w: fitted canvas", ErrResolutionUnsupported)
    }
    if err := ValidateVideoSize(fitted); err != nil {
        return VideoSize{}, fmt.Errorf("%w: fitted canvas", ErrResolutionUnsupported)
    }
    return fitted, nil
}
```

| Candidate | Maximum | Fitted result |
| --- | --- | --- |
| `1920x1080` | `1000x1000` | `1000x562` |
| `1080x1920` | `1000x1000` | `562x1000` |
| `1280x720` | `1920x1080` | `1280x720` |
| `3840x2160` | `1920x1080` | `1920x1080` |
| `1919x1079` | `1000x1000` | `1000x562` after independent even flooring |
| `32768x18432` | `1920x1080` | `1920x1080` |
| a positive candidate whose checked 64-bit ratio product overflows | any valid maximum | `resolution_unsupported` |
| `1920x1080` | `2x2` | Unsupported because the ideal height floors below two. |

The odd-candidate case is accepted by capped candidate validation, then each fitted output axis is floored to an even value. Candidate inputs are not capped at 16384. `ValidateVideoSize` continues to enforce even dimensions from 2 through 16384 for configured maxima and fitted output. Auto identity is tested with an odd candidate to prove the early return precedes every capped validation call. Use checked 64-bit products for ratio comparisons and scaling, returning `ErrResolutionUnsupported` only when those intermediates overflow or no positive even output fits.

Apply the fit after every receiver selection, receiver-information refresh, automatic HEVC selection, media-first H.264 selection, automatic HEVC-to-H.264 fallback, and Digest retry. Route each candidate through the one `prepareSelection` closure. Its body contains exactly one stable fit expression, `fitted, err := FitVideoSize(candidate, cfg.MaxResolution)`. Do not add per-branch fit call sites. Every setup, refresh, fallback, and retry callback invokes `prepareSelection`, so the one expression covers all routes and supports an exact one-match mutation anchor. The same cap and attempt snapshot reaches both `SetupMirrorWithCalibratedVideoPreparation` calls. Use fitted dimensions for capture preparation, encoder limits, and the existing `normalizedVideoCaptureKey` fields `maxWidth`, `maxHeight`, and `codec`. Publish actual dimensions separately, and only from H.264 SPS or the HEVC encoded-format/SPS path.

When `connectAndStream.prepareVideo` sees an existing same-codec group, reuse it for a capped entry only when `existing.key == fittedKey`. A changed fitted key detaches only the pending entry's association and starts/prepares the correct group. The producer proof must execute these orchestration paths with injected receiver, codec, Digest, and capture-preparation results. Auto keeps its existing candidate, normalization, and same-codec reuse behavior.

Snapshot the cap and attempt before stream publication. The required production anchors are `streamCfg.MaxResolution = copyVideoSize(entry.maxResolution)` exactly once in `connectAndStream` before both setup calls, and `resolutionCompleted[key] = completion` in the acknowledgement completion critical section. Retain exact `(target, attemptID)` maps for failures and completed release evidence. For a resolution failure, finish internal resource cleanup before publishing `resolution_unsupported`. A repeated acknowledgement after the reply is lost returns `already_retired` while a newer same-target attempt remains active. Unknown or wrong-target IDs return `attempt_mismatch` without mutation.

### Exact-pair disconnect state machine

Use `resolutionAttemptKey{target, attemptID}` for active, retiring, failure, and completed evidence. `resolutionFailures` and `resolutionCompleted` are daemon-owned maps initialized empty for each daemon instance and protected by `d.mu`. Use production signatures `func (d *Daemon) handleConnect(request Request) Response` and `func (d *Daemon) handleDisconnect(request Request) Response`. Rename the existing `req` parameter consistently inside each complete declaration before adding the pinned expressions that use `request`. In `handleConnect`, pin `connectKey := resolutionAttemptKey{target: target, attemptID: request.AttemptID}`. In attempt-aware `handleDisconnect`, use the compiling lookup `if _, ok := d.resolutionCompleted[key]; ok { return disconnectResponse(request, DisconnectAlreadyRetired, true) }` before the exact `active := d.streams[target]` lookup. The completion value is deliberately discarded with `_` because only membership is needed. Task 14 must anchor this exact blank-identifier form. The no-known-pair path returns `disconnectResponse(request, DisconnectAttemptMismatch, false)`. A completion records an admitted pair and a finished release. A lookup miss, status-row absence, timeout, or admission alone never creates completion evidence.

### Canonical socket envelopes

Use these complete JSON texts in the isolated Go producer tests and Python consumer fixtures. Start from unique forms that pass aggregate and ownership validation, then introduce exactly one duplicate member for each negative case.

```json
{"cmd":"connect","target":"192.0.2.10"}
{"cmd":"connect","target":"192.0.2.10","max_resolution":{"width":1920,"height":1080},"attempt_id":"00000000-0000-4000-8000-000000000001"}
{"cmd":"connect","target":"192.0.2.10","pin":"credential-canary"}
{"cmd":"connect","target":"192.0.2.10","audio":true,"volume":30,"max_resolution":{"width":1920,"height":1080},"attempt_id":"00000000-0000-4000-8000-000000000001","pin":"credential-canary"}
{"cmd":"connect","target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","pin":"credential-canary"}
{"cmd":"status"}
{"cmd":"disconnect","target":"192.0.2.10"}
{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","resolution_failure_ack":true}
```

The ID-only connect is valid only as credential resume of an already capped exact attempt and cannot allocate a stream. The closed allowed-member sets are exactly the ones in the preceding strict-wire paragraph. Presence-aware decoding rejects duplicate members recursively before any map conversion. Structural negative requests return fixed `code="invalid_input"`. Cleanup deadline returns `code="cleanup_timeout"`, exact target and attempt, and no `disconnect_outcome`. The Go tests assert process exit and response fields, and Python receives the resulting serializer output.


Use these exact Go field types and JSON names.

`VideoSize` is declared once in `internal/airplay`. Add `MaxResolution *VideoSize` to `StreamConfig`, copying it at setup entry. The following `Request` is in `internal/daemon` and uses the imported AirPlay value.

```go
type Request struct {
    Cmd                 string     `json:"cmd"`
    Target              string     `json:"target,omitempty"`
    Port                int        `json:"port,omitempty"`
    Pin                 string     `json:"pin,omitempty"`
    Audio               *bool      `json:"audio,omitempty"`
    Volume              *int       `json:"volume,omitempty"`
    MaxResolution       *airplay.VideoSize `json:"max_resolution,omitempty"`
    AttemptID           string     `json:"attempt_id,omitempty"`
    ResolutionFailureAck bool       `json:"resolution_failure_ack,omitempty"`
}
```

Add the exact completion and failure types in `internal/daemon`.

```go
type DisconnectOutcome string

const (
    DisconnectActiveStopped DisconnectOutcome = "active_stopped"
    DisconnectFailureAcknowledged DisconnectOutcome = "failure_acknowledged"
    DisconnectAlreadyRetired DisconnectOutcome = "already_retired"
    DisconnectAttemptMismatch DisconnectOutcome = "attempt_mismatch"
)

type ResolutionFailure struct {
    Target string `json:"target"`
    AttemptID string `json:"attempt_id"`
    Code string `json:"code"`
}

type resolutionAttemptKey struct {
    target string
    attemptID string
}

type resolutionCompletion struct {
    priorOutcome DisconnectOutcome
    completedAt time.Time
}
```

Append `Target string`, `AttemptID string`, `DisconnectOutcome DisconnectOutcome`, `Code string`, and `ResolutionFailures []ResolutionFailure` to the existing `Response`, using JSON names `target,omitempty`, `attempt_id,omitempty`, `disconnect_outcome,omitempty`, `code,omitempty`, and `resolution_failures,omitempty`. Append mutex-protected `resolutionFailures map[resolutionAttemptKey]ResolutionFailure` and `resolutionCompleted map[resolutionAttemptKey]resolutionCompletion` to `Daemon`, initialized once per daemon. The completion store is `d.resolutionCompleted[key] = completion` under `d.mu`. `disconnectResponse(request Request, outcome DisconnectOutcome, ok bool) Response` combines the current aggregate state with the requested exact pair, closed outcome, and exact `ok` bool.

 `decodeControlRequest(dec *json.Decoder) (Request, error)` retains the old auto-request compatibility. A request containing any new resolution or attempt member uses the strict allowlist. Resolution-aware connect permits only `cmd`, `target`, `port`, `pin`, `audio`, `volume`, `max_resolution`, and `attempt_id`. Attempt-aware disconnect permits only `cmd`, `target`, `attempt_id`, and `resolution_failure_ack`. Reject all extra members, duplicate members, explicit nulls, wrong types, and new fields on unrelated commands. Maximum is an object with exactly integer `width` and `height`, even in 2..16384. Reject booleans, fractions, exponent notation, strings, arrays, overflow, odd values, and partial/extra objects. Attempt ID matches ASCII `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. A maximum requires explicit target and ID. Initial connect requires both or neither. ID without maximum is accepted only when resuming an existing capped stream with that exact ID. A present acknowledgement flag must be exact JSON `true`; ID-only disconnect can stop an active attempt but cannot retire detached failure evidence. Reject malformed inputs before stream, worker, group, credential, or completion allocation.

The canonical argv suffixes are as follows.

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

Options are ordered `--audio`, `--volume`, `--max-resolution`, `--attempt-id`, then final credential. Legacy wrappers omit all new fields. `ConnectWithOptions` copies optional pointer inputs into a new `daemon.Request`. `DisconnectAttempt` sends only target, exact attempt ID, and the acknowledgement bool. The five public capability tokens are `capabilities-v1`, `status-source`, `status-source-complete`, `target-volume`, and `target-resolution`. Keep the complete ten-row ctl help fixture in Task 5 as the exact fixture source for this parser evidence.

Credential resume is checked under the daemon mutex before state mutation, prompt clearing, or credential delivery.

| Existing stream | Resume fields | Result |
| --- | --- | --- |
| Auto | no maximum and no ID | Retain auto and existing relay behavior |
| Auto | well-formed maximum or attempt ID introduced | `code="invalid_input", error="stale_start_options"`, no prompt consumption or snapshot mutation |
| Capped A | maximum omitted, exact A supplied | Retain snapshotted cap and A |
| Capped A | identical cap and exact A repeated | Retain cap and A |
| Capped A | well-formed missing/different ID or changed maximum | `code="invalid_input", error="stale_start_options"`, no prompt consumption or snapshot mutation |
| Auto or capped A | explicit null, partial/extra object, wrong type, malformed member, malformed token, or contradictory new-field combination | `code="invalid_input", error="invalid_input"`, no prompt consumption or snapshot mutation |
| No active stream | maximum and fresh attempt supplied, with optional upfront credential | Allocate an ordinary new capped attempt |
| No active stream | well-formed attempt only | `code="invalid_input", error="stale_start_options"`, no stream allocation |
| Any target | admitted retired pair reused | `code="invalid_input", error="attempt_reused"`, no mutation |

The fixed structural negative envelope is `{"ok":false,"state":"idle","has_audio":false,"audio_muted":false,"error":"invalid_input","code":"invalid_input"}` with current aggregate state when available. This is used for malformed members and contradictory new-field combinations. A well-formed request that conflicts with an existing auto/capped snapshot uses the same `code="invalid_input"` but fixed `error="stale_start_options"`; it is a snapshot-comparison failure, not a structural decode failure. Reuse of an admitted retired pair uses fixed `error="attempt_reused"`. The fixed cleanup deadline envelope includes exact target and `attempt_id`, `code="cleanup_timeout"`, `error="cleanup_timeout"`, `ok=false`, and deliberately omits `disconnect_outcome`.

`StreamInfo` distinguishes effective capture limits from actual encoded evidence. Its optional fields are `AttemptID string`, `EffectiveWidth int`, `EffectiveHeight int`, `VideoWidth int`, and `VideoHeight int` with JSON names `attempt_id`, `effective_width`, `effective_height`, `video_width`, and `video_height`. Effective size comes from fitted group key. Actual size comes only from H.264 SPS or HEVC encoded-format/SPS publication. Add `EncodedVideoSize() (VideoSize, bool)`, `recordEncodedVideoSize(width, height int) error`, and `EffectiveVideoSize() (VideoSize, bool)` on `MirrorSession`. Publish width/height atomically. Oversize actual output returns `ErrResolutionUnsupported` before media forwarding. The status serializer never fills actual fields from effective size or source geometry.

Write `status-target-resolution-streaming.json` from this canonical producer serialization, keeping the distinct source, effective, and encoded pairs.

```json
{"ok":true,"state":"streaming","device":"TV","device_ip":"192.0.2.10","has_audio":false,"audio_muted":false,"streams":[{"device":"TV","device_ip":"192.0.2.10","state":"streaming","has_audio":false,"audio_muted":false,"volume_state":"unrequested","audio_closed":true,"attempt_id":"00000000-0000-4000-8000-000000000001","effective_width":1000,"effective_height":562,"video_width":996,"video_height":560,"source":{"type":1,"width":1920,"height":1080,"x":0,"y":0,"has_position":true}}]}
```

Write `status-target-resolution-failure.json` from this detached-failure serializer output.

```json
{"ok":true,"state":"idle","has_audio":false,"audio_muted":false,"resolution_failures":[{"target":"192.0.2.10","attempt_id":"00000000-0000-4000-8000-000000000001","code":"resolution_unsupported"}]}
```

`disconnect-target-resolution-outcomes.json` contains an array of four serializer outputs. Each has `state`, `has_audio`, `audio_muted`, `target="192.0.2.10"`, and requested `attempt_id="00000000-0000-4000-8000-000000000001"`. `active_stopped`, `failure_acknowledged`, and `already_retired` require `ok=true` and exit 0. `attempt_mismatch` requires `ok=false` and exit 1. `already_retired` may have aggregate state `streaming` while B owns the target. The negative timeout uses the complete fixed envelope in this task, without any `disconnect_outcome`.



Reconstruct each file separately with `_resolution_postimages(*, source_root: Path) -> dict[str, str]`: read the complete 0004 postimage declarations using the existing file-section parser with patch inputs explicitly rooted at `source_root`, then apply 0005 hunks to their exact source positions while checking every old/context line. Never concatenate unrelated hunks or packages. `resolution_proof_files(sources: dict[str, str], *, source_root: Path) -> dict[str, str]` starts from the existing `_volume_proof_files` support inventory, reads any support files from that explicit root, removes its `_VOLUME_DAEMON_BOUNDARY.connectAndStream` stub, and inserts the complete production `connectAndStream` and `setupMirrorSession` declarations. Preserve production entry points and their nested closures byte-for-byte. Include their receiver selection, setup wrappers, `normalizedVideoCaptureKey`, `getOrStartPreparedCaptureGroup`, `getOrStartCaptureGroup`, `finishCaptureGroup`, `daemonCleanup.run`, detach methods, and the new resolution/failure/completion helpers in the dependency closure. Retain the full declaration bodies in the carried patch context so materialization never requires an unmentioned upstream file.

The proof boundary may replace capture/device I/O, protocol request/response bytes, clock sources, credential storage, encoder-frame arrival, and socket endpoints with typed standard-library fixtures. It cannot define or replace `FitVideoSize`, candidate selection, `prepareSelection`, `setupMirrorSession`, `connectAndStream`, group-key comparison, failure publication, completion lookup, or cleanup joins. Receiver refresh fixtures return `3840x2160` followed by `32768x18432` under a `1920x1080` cap. The fallback fixture refuses HEVC preparation with the existing automatic-codec-unavailable error, records release of the failed association, and accepts the resulting H.264 preparation. The Digest fixture makes the first setup return the existing credentials-required result, then verifies the second actual setup call receives the same copied cap/attempt and fits its refreshed candidate. A changed-key fixture gives both attempts the same codec but different fitted keys and asserts distinct group identity while an unaffected member retains its original group.

Extract and compile the complete declarations in the following package inventory.

- `internal/airplay`: `type VideoSize`, `ValidateVideoSize`, `FitVideoSize`, `type StreamConfig`, `copyVideoSize`, `type MirrorSession`, `EncodedVideoSize`, `recordEncodedVideoSize`, `EffectiveVideoSize`, `setupMirrorSession`, and the setup entry points that call it. Test the real `prepareSelection` closure after control/audio receiver refresh, media-first H.264 selection, HEVC-to-H.264 fallback, and a Digest retry. The boundary supplies typed receiver-info selections, protocol responses, encoded-format events, and capture-preparation outcomes. It does not replace `prepareSelection` or `connectAndStream` with translated logic.
- `internal/daemon`: `type Request`, `type StreamInfo`, `type ResolutionFailure`, `type Response`, `type activeStream`, `type resolutionAttemptKey`, `type resolutionCompletion`, `type Daemon`, `decodeControlRequest`, `connectAndStream`, `handleConnect`, `handleDisconnect`, `publishStreamSessionLocked`, `detachStreamLocked`, `statusResponseLocked`, and the exact failure/completion helpers. Preserve full function bodies including outer worker finalization, cleanup order, lock boundaries, and completion-channel closure.
- `cmd/doubletake-ctl`: `parseMaxResolution`, `parseConnectArgs`, `parseDisconnectArgs`, and `main` through the pre-client parse refusal. Assert no `daemonclient.New` call on malformed input.
- `internal/daemon/daemonclient`: `type Client`, `New`, legacy `Connect`, legacy `ConnectWithAudio`, `ConnectWithOptions`, legacy `Disconnect`, and `DisconnectAttempt`, with a local recording `send` boundary that serializes the actual request types.

Every extracted declaration is compiled in its production package. For each setup/fallback trace, the Go assertion runs before JSON trace emission. The Python consumer selects the exact trace and asserts its complete attempt, maximum, codec, fitted-size, actual-size or group-identity fields. A build or extraction error cannot satisfy a behavior assertion.

Register each capped worker count and its completion channel before publishing its stream entry. The channel closes only after the worker can no longer allocate or publish resources and all resources owned by that attempt have settled. Keep a single release owner per exact pair. A second attempt-aware disconnect that sees the owner in progress joins that same completion. Re-evaluate the exact pair under `d.mu` after every join. If resolution cleanup has finished, its failure entry remains visible until the joiner atomically removes that exact failure and records completed evidence. Never detach by target text when the attempt ID differs.

For `resolution_failure_ack=true`, perform the cases in this order under `d.mu`.

1. A completed exact pair returns `already_retired` before inspecting a newer active stream at that target.
2. A pair with release already in progress joins outside locks, then re-enters the state machine and returns only after exact completion or the handler deadline.
3. A matching active or retiring attempt reserves the one release owner, cancels and detaches only that attempt, settles its workers and resources, stores completion evidence, retires only its failure record, and returns `active_stopped`.
4. A published detached failure with cleanup already complete is removed atomically with completion evidence and returns `failure_acknowledged`.
5. An unknown or mismatched pair returns `attempt_mismatch` without changing active streams, capture groups, failures, or completion evidence.

An ID-only disconnect may stop an exact active attempt but cannot retire a detached resolution failure. The application always sends the acknowledgement form for capped cleanup. Natural termination and legacy target-wide disconnect also record completion for any admitted capped attempt they actually release. Attempt reuse is refused for the rest of the daemon lifetime. Completion evidence contains no credential, has no TTL, and cannot cross to a new daemon instance.

Wait and cleanup outside `d.mu`, `captureStartMu`, and `capturePortalMu`. No worker joins itself. A two-request race has one resource-release owner. A client timeout never makes the owner disappear and never creates completion evidence. The handler has one total `resolutionDisconnectTimeout = 4.0 * time.Second` budget including any join and observation. It must return the fixed `cleanup_timeout` negative envelope before the application `CONTROL_TIMEOUT = 5.0` deadline, leaving one second for process startup, socket transit, response decoding, and final authority revalidation. The timeout envelope carries target and original attempt ID, `code="cleanup_timeout"`, and `error="cleanup_timeout"`. It has no `disconnect_outcome`, does not retire a failure, and retains the in-progress owner for a later exact retry.

An acknowledgement applied under the mutex removes the failure and stores `priorOutcome` plus completion time before response encoding or writing. A lost reply does not undo either change. A retry for A therefore returns `already_retired` even while B is streaming at the same target. Unknown C and A at another target return `attempt_mismatch`. The exact evidence is scoped to the authenticated daemon instance. A replacement daemon cannot settle A from an empty status response. Existing receipt-backed proof of exact old-daemon termination remains the separate recovery authority.

The named Go tests `TestDisconnectAttemptActiveAndDetachedFailure`, `TestDisconnectAttemptLostReplyThenNewerAttempt`, `TestDisconnectUnknownAttemptDoesNotMutate`, `TestDisconnectAttemptJoinsInProgressCleanup`, and `TestResolutionCompletionEvidenceLifetime` must assert the state transitions, no-lock wait, single release owner, no premature success, handler timeout, preserved failure, completion retention, newer-attempt isolation, wrong-target behavior, attempt reuse refusal, and daemon-instance separation described above.

### Step 3: Build the reproducible standard-library-only proof

`tests/backend/test_carried_target_resolution_patch.py` must reconstruct complete Go declarations from the 0001..0005 patch postimages, preserve file boundaries, and compile the actual parser, decoder, fit, setup/fallback, group, status, failure, and disconnect code. Inject only existing seams for capture, receiver setup, encoded-format publication, credentials, clocks, and socket I/O. Do not replace the mechanism under test with Python logic.

Use this command shape inside the proof test and in the task report. Every extracted package boundary gets its own offline `go test` process. The four directories are the actual producer packages compiled by the existing carried-volume proof.

```python
packages = (
    "internal/airplay",
    "internal/daemon",
    "cmd/doubletake-ctl",
    "internal/daemon/daemonclient",
)
outputs = []
selected_package = os.environ.get("AIRPLAY_RESOLUTION_GO_PACKAGE")
selected_case = os.environ.get("AIRPLAY_RESOLUTION_GO_CASE")
assert (selected_package is None) == (selected_case is None)
for package in packages:
    command = [go, "test", "-count=1", "-v"]
    if selected_package is not None:
        command += ["-run", selected_case if package == selected_package else "^$"]
    command.append(".")
    result = subprocess.run(
        command,
        cwd=proof_root / package,
        env={
            **os.environ,
            "CGO_ENABLED": "0", "GOPROXY": "off", "GOSUMDB": "off",
            "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": "",
        },
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, f"{package}:\n{result.stdout}{result.stderr}"
    outputs.append(result.stdout)
traces = [
    json.loads(line.removeprefix("TRACE_JSON="))
    for package_output in outputs
    for line in package_output.splitlines()
    if line.startswith("TRACE_JSON=")
]
assert traces
```

The proof root contains one local `go.mod`; do not replace these four calls with `go test .` at the root or with a root `./...` invocation. Keep production declarations in their original package files and aggregate traces only after all four package commands succeed.

`materialize_carried_resolution_proof(destination, *, source_root)` recreates only the caller-provided disposable destination and leaves the persistent canonical `source_root`, repository, and patch files untouched. It resolves and records `source_root` once in `destination/source-root.txt`, reads all patch and support inputs from that root, and never follows a module-relative `PATCHES` global after a helper module has been imported from another copied tree. Pass the root explicitly into `_resolution_postimages(source_root=source_root)` and `resolution_proof_files(sources, source_root=source_root)`, including any reused patch-parser or support-file loader. The caller keeps `source_root` alive for the full baseline, mutation, restore, and guard sequence. The materializer is safe to call repeatedly for the same destination so each mutation baseline starts from pristine postimages.

`carried_target_resolution_traces(proof_root, source_root=...)` with a supplied `proof_root` requires an explicit existing source root and an existing proof tree whose `source-root.txt` equals that resolved root. It compiles and executes that exact tree without calling the materializer, rewriting source, or returning cached traces. This preserves a caller's disposable mutation through baseline, mutant, and restored runs. When `proof_root` is omitted, resolve the supplied source root or the repository root once, materialize a private temporary tree, execute it, and remove only that temporary tree. Do not cache traces across source roots, selected Go cases, or changes to proof-tree bytes.


Add the required Go categories `TestParseResolutionConnectAndDisconnect`, `TestDecodeResolutionRequestStrict`, `TestResolutionClientRequestEnvelopes`, `TestResolutionSnapshotAndCredentialResume`, `TestFitVideoSize`, `TestResolutionFitAfterRefreshFallbackAndDigestRetry`, `TestResolutionCaptureGroupsAndEncodedSize`, `TestResolutionFailurePublishedAfterCleanup`, `TestDisconnectAttemptActiveAndDetachedFailure`, `TestDisconnectAttemptLostReplyThenNewerAttempt`, `TestDisconnectUnknownAttemptDoesNotMutate`, `TestDisconnectAttemptJoinsInProgressCleanup`, `TestResolutionCompletionEvidenceLifetime`, and `TestResolutionStatusEnvelopes`. Include the exact malformed member, duplicate key, retry, cleanup, group isolation, and actual-size cases from the specification.

For the required Go categories, declare subtests `refresh`, `fallback`, and `digest` in `TestResolutionFitAfterRefreshFallbackAndDigestRetry`, and `changed_fitted_key` in `TestResolutionCaptureGroupsAndEncodedSize`. Use these exact assertion messages before emitting the corresponding trace: `refresh_effective_width_exceeded_maximum`, `fallback_effective_width_exceeded_maximum`, and `digest_effective_width_exceeded_maximum` in `TestResolutionFitAfterRefreshFallbackAndDigestRetry`; `changed_fitted_key_reused` in `TestResolutionCaptureGroupsAndEncodedSize`; `completion_evidence_missing` in both lost-reply and completion-lifetime checks; `completed_attempt_checked_after_active_target` when A does not return `already_retired` while B is active; and `unknown_attempt_not_mismatch` when C is not refused. The refresh, fallback, and Digest subtests assert their encoded-size bound in the injected capture-preparation callback as soon as it receives `(width, height, codec)`, before starting an encoder or returning a setup result. A removed fit therefore reaches the exact named assertion even if a later encoder check would also reject it. The lost-reply test asserts `completion_evidence_missing` immediately after applying A's acknowledgement and again after admitting B, before the retry. It then asserts `completed_attempt_checked_after_active_target` specifically on A's repeated outcome with B active. Unknown C is checked separately with `unknown_attempt_not_mismatch`. These are distinct executed Go assertions.

 When the materialized Go assertion fails, its exact string is included in the selected pytest node's subprocess failure output.


```python
import os
from pathlib import Path


def one_trace(name):
    configured = os.environ.get("AIRPLAY_RESOLUTION_PROOF_ROOT")
    proof_root = Path(configured) if configured else None
    configured_source = os.environ.get("AIRPLAY_RESOLUTION_SOURCE_ROOT")
    source_root = Path(configured_source) if configured_source else None
    matches = [item for item in carried_target_resolution_traces(
        proof_root, source_root=source_root,
    ) if item["trace"] == name]
    assert len(matches) == 1, (name, matches)
    return matches[0]


def test_refresh_preserves_cap_trace():
    trace = one_trace("refresh_preserves_cap")
    assert trace["attempt_id"] == trace["expected_attempt_id"]
    assert trace["effective_width"] <= trace["maximum_width"]


def test_fallback_preserves_cap_trace():
    trace = one_trace("fallback_preserves_cap")
    assert trace["attempt_id"] == trace["expected_attempt_id"]
    assert trace["effective_width"] <= trace["maximum_width"]


def test_digest_preserves_cap_trace():
    trace = one_trace("digest_preserves_cap")
    assert trace["attempt_id"] == trace["expected_attempt_id"]
    assert trace["digest_effective_width"] <= trace["maximum_width"]


def test_changed_fitted_key_refuses_old_group_trace():
    trace = one_trace("changed_fitted_key")
    assert trace["old_group_id"] != trace["new_group_id"]


def test_lost_reply_newer_attempt_trace():
    trace = one_trace("lost_reply_newer_attempt")
    assert trace["disconnect_outcome"] == "already_retired"
    assert trace["active_attempt_id"] == trace["newer_attempt_id"]
    assert trace["newer_resources_unchanged"] is True


def test_unknown_attempt_mismatch_trace():
    trace = one_trace("unknown_attempt")
    assert trace["disconnect_outcome"] == "attempt_mismatch"
    assert trace["newer_resources_unchanged"] is True
```

The Task 14 selector supplies both `AIRPLAY_RESOLUTION_GO_PACKAGE` and `AIRPLAY_RESOLUTION_GO_CASE`. In that mode, compile all four packages, execute only the exact category/subtest in the selected package, and run the other three with `-run '^$'`. A Go mutant is checked by that selected category's assertion and its corresponding Python trace node. The default full producer proof still executes every required Go category in all four packages. Require nonempty selected traces and the named Go assertion's executed failure. Compiler diagnostics and build failures are excluded.

 The refresh/fallback/Digest Go assertions use the exact failure strings `refresh_effective_width_exceeded_maximum`, `fallback_effective_width_exceeded_maximum`, and `digest_effective_width_exceeded_maximum`, respectively. Those assertions run before emitting their trace. This is the test seam Task 14 uses to run a selected trace against a mutated, disposable materialized source tree.


Use a separately available local reference clone only when `BACKEND_REFERENCE` is explicitly supplied. Verify its detached HEAD and apply all five patches with `git apply --check --whitespace=error-all`. Never fetch a protected or unrelated source.

### Step 4: Run the producer and parser proof

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
CGO_ENABLED=0 GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local GOWORK=off GOFLAGS= \
"$PYTHON" -m pytest -q tests/backend/test_carried_source_patch.py tests/backend/test_carried_target_resolution_patch.py --basetemp="$(mktemp -d /tmp/ap-res-t6-green-XXXXXX)"
git apply --numstat vendor/doubletake/0001-capture-report-selected-source.patch
git apply --numstat vendor/doubletake/0002-status-report-selected-source.patch
git apply --numstat vendor/doubletake/0003-capability-tokens.patch
git apply --numstat vendor/doubletake/0004-target-volume.patch
git apply --numstat vendor/doubletake/0005-target-resolution.patch
sha256sum vendor/doubletake/0001-capture-report-selected-source.patch vendor/doubletake/0002-status-report-selected-source.patch vendor/doubletake/0003-capability-tokens.patch vendor/doubletake/0004-target-volume.patch vendor/doubletake/0005-target-resolution.patch
```

Replace the child selector in `tests/backend/test_carried_source_patch.py::test_producer_proof_reports_missing_go_with_git_available` at baseline lines 184–220 with the exact four repository-relative node IDs below. The resolution producer is in the new test file. Resolve the repository once as `repository = PATCHES.parents[1]` and use it as `cwd` for both subprocesses. Retain the existing temporary `PATH` containing Git and excluding Go.

```python
child_nodes = (
    "tests/backend/test_carried_source_patch.py::test_carried_patch_chain_is_parseable",
    "tests/backend/test_carried_source_patch.py::test_complete_token_requires_complete_producer",
    "tests/backend/test_carried_source_patch.py::test_target_volume_patch_executes_carried_contract",
    "tests/backend/test_carried_target_resolution_patch.py::test_target_resolution_patch_executes_carried_contract",
)
repository = PATCHES.parents[1]
environment = {**os.environ, "PATH": path, "PYTHONDONTWRITEBYTECODE": "1"}
collection = subprocess.run(
    [sys.executable, "-m", "pytest", "--collect-only", "-q", *child_nodes],
    cwd=repository, env=environment, capture_output=True, text=True,
    timeout=60, check=False,
)
collected = tuple(
    line.strip() for line in collection.stdout.splitlines()
    if line.strip().startswith("tests/") and "::" in line
)
assert collection.returncode == 0, collection.stdout + collection.stderr
assert collected == child_nodes, (child_nodes, collected, collection.stdout)
result = subprocess.run(
    [sys.executable, "-m", "pytest", *child_nodes,
     "--basetemp", str(tmp_path / "pytest"),
     "-q", "-rA", "--tb=short", "--color=no"],
    cwd=repository, env=environment, capture_output=True, text=True,
    timeout=60, check=False,
)
output = result.stdout + result.stderr
assert result.returncode == 1, output
assert "3 failed, 1 passed" in output, output
assert output.count("Go toolchain is required") >= 3, output
assert "Install Go" in output and "PATH" in output, output
assert "FileNotFoundError" not in output, output
assert f"PASSED {child_nodes[0]}" in output, output
assert all(f"FAILED {node}" in output for node in child_nodes[1:]), output
```

Collection must equal this ordered inventory exactly. Do not construct the fourth node with the current module's `__file__`. Collection imports do no Go work, and execution runs three distinct producer nodes plus the independent Git parser. Neither subprocess selects the missing-Go regression itself.

### Step 5: Commit

```bash
git add vendor/doubletake/0005-target-resolution.patch tests/backend/test_carried_source_patch.py tests/backend/test_carried_target_resolution_patch.py tests/backend/carried_target_resolution_proof.py tests/fixtures/backend/status-target-resolution-streaming.json tests/fixtures/backend/status-target-resolution-failure.json tests/fixtures/backend/disconnect-target-resolution-outcomes.json
git commit -m "feat(doubletake): carry target resolution and attempt correlation"
```

## Task 7: Decode status and attempt-aware disconnect responses at the process boundary

**Implementer tier:** Capable

**Lane/category:** Python backend response decoder / wire evidence

**Dependencies:** Task 5 and Task 6

**Files:**

- Modify: `src/airplay_linux/backend/contract.py:200-365,430-750`
- Modify: `src/airplay_linux/backend/control.py:1-40,878-1080,1160-1305,1540-1600` (the dedicated `PublishedDoubletakeControl.submit_credential` production range is `878-972`)
- Modify: `tests/backend/test_credential_relay.py`
- Modify: `tests/backend/test_contract.py`
- Modify: `tests/backend/test_control.py`
- Create: `tests/fixtures/backend/status-target-resolution-mixed.json`
- Create: `tests/fixtures/backend/disconnect-target-resolution-replies.json`

**Interfaces:**

- Consumes: Go status and disconnect envelopes emitted by Task 6, the `DisconnectReply` type from Task 5, existing `BackendStream` and `StatusReply` aggregate rules, and the dedicated `run_credential` process boundary in `PublishedDoubletakeControl.submit_credential` at `src/airplay_linux/backend/control.py:878-972`.
- Produces: `BackendStream.attempt_id: str | None`, `effective_size: Size | None`, and `video_size: Size | None`. Missing or malformed present stream attempt IDs decode to `None` without coercion. A valid wrong token remains unchanged and distinguishable. Malformed failure-record tokens remain protocol-invalid.
- Produces: `_decode_stream_attempt_id(value: object) -> str | None`, used only for optional stream identity normalization. Failure-record validation requires a valid exact token independently.
- Produces: `ResolutionFailure(target: str, attempt_id: str, code: Literal["resolution_unsupported"])` and `StatusReply.resolution_failures: tuple[ResolutionFailure, ...]`.
- Produces: `decode_disconnect(value: object, *, target: str, attempt_id: str) -> DisconnectReply | Err`.
- Produces: `_response_object` parsing raw `CommandOutput.stdout` with recursive duplicate-key rejection before any dictionary decoder runs.
- Produces: `PublishedDoubletakeControl.request` decoding attempt-aware disconnect before generic acknowledgements and mapping exact mismatch to `cleanup_timeout`.
- Produces: `PublishedDoubletakeControl.submit_credential` decoding the fixed acknowledged-negative envelopes `code="invalid_input"` with `error` in `{"invalid_input", "stale_start_options", "attempt_reused"}` and `code="cleanup_timeout", error="cleanup_timeout"` before the generic credential rejection branch, while preserving `reply_at`, `reply_accepted=False`, and post-reply authority handling.

### Step 1: Add red decoder tests from real process stdout

Use `CommandOutput.stdout` rather than only pre-built dictionaries. Import `DisconnectReply` and `decode_disconnect` from `airplay_linux.backend.contract`, and `DisconnectPayload`, `PublishedDoubletakeControl`, `BackendOperation`, and `EmptyPayload` from `airplay_linux.backend.control`. Add `Size` to the existing `airplay_linux.domain.resources` imports. Define `ATTEMPT = "00000000-0000-4000-8000-000000000001"` at module scope and declare the `resolution_control` fixture before its tests.

```python
def duplicate_json_member(document, object_path, member):
    def encode(value, path):
        if isinstance(value, dict):
            pairs = [json.dumps(key) + ":" + encode(item, path + (key,))
                     for key, item in value.items()]
            if path == object_path:
                assert member in value
                pairs.append(json.dumps(member) + ":" + encode(value[member], path + (member,)))
            return "{" + ",".join(pairs) + "}"
        if isinstance(value, list):
            return "[" + ",".join(encode(item, path + (index,))
                                   for index, item in enumerate(value)) + "]"
        return json.dumps(value)
    return encode(document, ()).encode("utf-8")


ATTEMPT = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def resolution_control():
    process = _Process([])
    base = secure_profile()
    control = PublishedDoubletakeControl(
        process, replace(base, features=replace(base.features, target_resolution=True)),
    )
    return control, process


@pytest.mark.asyncio
@pytest.mark.parametrize(("wire_kind", "object_path", "member"), [
    ("status", (), "resolution_failures"),
    ("status", ("streams", 0), "attempt_id"),
    ("status", ("streams", 0), "effective_width"),
    ("status", ("streams", 0), "video_height"),
    ("status", ("resolution_failures", 0), "attempt_id"),
    ("disconnect", (), "target"),
    ("disconnect", (), "attempt_id"),
    ("disconnect", (), "disconnect_outcome"),
], ids=["status-failures", "stream-attempt", "stream-effective", "stream-video",
        "failure-attempt", "disconnect-target", "disconnect-attempt", "disconnect-outcome"])
async def test_resolution_process_response_rejects_duplicate_members(
    resolution_control, wire_kind, object_path, member,
):
    control, process = resolution_control
    unique = (
        b'{"ok":true,"state":"streaming","device":"TV",'
        b'"device_ip":"192.0.2.10","has_audio":false,"audio_muted":false,'
        b'"owner_token":"owner-token",'
        b'"instance_uuid":"00000000-0000-0000-0000-000000000009",'
        b'"socket_path":"/run/user/1000/private.sock","protocol_version":"v1",'
        b'"streams":[{"device":"TV","device_ip":"192.0.2.10",'
        b'"state":"streaming","has_audio":false,"audio_muted":false,'
        b'"attempt_id":"00000000-0000-4000-8000-000000000001",'
        b'"effective_width":1920,"effective_height":1080,'
        b'"video_width":1280,"video_height":720}]}'
    )
    document = json.loads(unique)
    document["resolution_failures"] = [{
        "target": "192.0.2.20", "attempt_id": "foreign-attempt",
        "code": "resolution_unsupported",
    }]
    operation, receiver, payload = BackendOperation.status, None, EmptyPayload()
    if wire_kind == "disconnect":
        document = {
            "ok": True, "state": "idle", "has_audio": False, "audio_muted": False,
            "target": "192.0.2.10", "attempt_id": ATTEMPT,
            "disconnect_outcome": "active_stopped",
        }
        operation, receiver = BackendOperation.disconnect, target()
        payload = DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True)
        async def admitted(operation, receiver, fence):
            return Ok(value=None)
        control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps(document))]
    accepted = await control.request(operation, receiver, payload, context(), dispatch_fence=_open_fence)
    assert isinstance(accepted, Ok)
    if wire_kind == "status":
        assert accepted.value.streams[0].video_size == Size(width=1280, height=720)
    else:
        assert accepted.value.outcome == "active_stopped"

    duplicate = duplicate_json_member(document, object_path, member)
    process.outputs = [output(duplicate)]
    rejected = await control.request(operation, receiver, payload, context(), dispatch_fence=_open_fence)
    assert isinstance(rejected, Err)
    assert rejected.error.code is ErrorCode.dependency_incompatible
```

Add separate raw-stdout cases that start from the same canonical aggregate-consistent envelope and introduce exactly one duplicate for top-level `device_ip`, stream `attempt_id`, `effective_width`, `video_height`, the `resolution_failures` list member, and `resolution_failures[0].attempt_id`. Each duplicate is rejected by recursive `object_pairs_hook` before dictionary decoding. A disposable mutation removing only `object_pairs_hook=reject_duplicates` makes the duplicate-specific assertion fail while the unique control remains green.

```python
@pytest.mark.asyncio
async def test_attempt_disconnect_requires_exact_completion_envelope():
    value = {
        "ok": True, "state": "streaming", "has_audio": False,
        "audio_muted": False, "target": "192.0.2.10",
        "attempt_id": ATTEMPT, "disconnect_outcome": "already_retired",
    }
    decoded = decode_disconnect(value, target="192.0.2.10", attempt_id=ATTEMPT)
    assert isinstance(decoded, DisconnectReply)
    assert decoded.outcome == "already_retired"
    assert isinstance(
        decode_disconnect({**value, "attempt_id": "other"},
                          target="192.0.2.10", attempt_id=ATTEMPT),
        Err,
    )
```


Add these Task 7 process-boundary negative cases in `tests/backend/test_control.py`. Handle the fixed code branch before all positive status/disconnect decoders and generic negative-response handling.

```python
@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "error", "expected"), [
    ("invalid_input", "invalid_input", ErrorCode.invalid_input),
    ("invalid_input", "stale_start_options", ErrorCode.invalid_input),
    ("invalid_input", "attempt_reused", ErrorCode.invalid_input),
    ("cleanup_timeout", "cleanup_timeout", ErrorCode.cleanup_timeout),
])
async def test_resolution_fixed_negative_codes_precede_completion_decode(
    resolution_control, code, error, expected,
):
    control, process = resolution_control
    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps({
        "ok": False, "state": "streaming", "has_audio": False,
        "audio_muted": False, "target": "192.0.2.10",
        "attempt_id": ATTEMPT, "code": code, "error": error,
    }), exit_code=1)]
    operation = BackendOperation.disconnect
    payload = DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True)
    if error in {"stale_start_options", "attempt_reused"}:
        operation = BackendOperation.connect
        payload = ConnectPayload(
            max_resolution=Size(width=1920, height=1080), attempt_id=ATTEMPT,
        )
    result = await control.request(
        operation, target(), payload, context(), dispatch_fence=_open_fence,
    )
    assert isinstance(result, Err)
    assert result.error.code is expected
    assert len(process.calls) == 1
```

Add this separate process-boundary regression in `tests/backend/test_credential_relay.py`. It must use the existing `_CredentialRecordingProcess`, `_RelayAuthority`, `CommandOutput`, `CredentialPayload`, and `run_credential` seam, so the test does not exercise `PublishedDoubletakeControl.request`.

```python
@pytest.mark.parametrize(("code", "error", "expected_code"), [
    ("invalid_input", "invalid_input", ErrorCode.invalid_input),
    ("invalid_input", "stale_start_options", ErrorCode.invalid_input),
    ("invalid_input", "attempt_reused", ErrorCode.invalid_input),
    ("cleanup_timeout", "cleanup_timeout", ErrorCode.cleanup_timeout),
])
def test_resolution_credential_runner_decodes_fixed_negative_codes(
    resolution_profile, code, error, expected_code,
):
    process = _CredentialRecordingProcess(CommandOutput(
        exit_code=1,
        stdout=json.dumps({
            "ok": False, "state": "idle", "has_audio": False,
            "audio_muted": False, "code": code, "error": error,
        }).encode(),
        stderr=b"",
    ))
    control = PublishedDoubletakeControl(
        process, resolution_profile, record=object(), authority=_RelayAuthority(),
    )
    result = asyncio.run(control.submit_credential(
        target(),
        CredentialPayload(
            value=SensitiveText("credential-fixed-negative-canary"),
            max_resolution=Size(width=1920, height=1080),
            attempt_id=ATTEMPT,
        ),
        SimpleNamespace(), dispatch_fence=lambda: Ok(value=None),
    ))
    assert isinstance(result, CredentialDispatchFailure)
    assert result.dispatch_state == "acknowledged"
    assert result.error.code is expected_code
    assert result.error.detail == error
    assert result.reply_at is not None and result.reply_accepted is False
    assert len(process.credential_calls) == 1


@pytest.mark.parametrize("stdout", [
    b'{"ok":false,"code":"invalid_input","error":"stale_start_options",'
    b'"error":"attempt_reused"}',
    b'{"ok":true,"code":"invalid_input","error":"invalid_input"}',
    b'{"ok":false,"code":"invalid_input","error":"receiver_rejected"}',
    b'{"ok":false,"code":"cleanup_timeout","error":"invalid_input"}',
])
def test_resolution_credential_runner_rejects_malformed_or_contradictory_fixed_negatives(
    resolution_profile, stdout,
):
    process = _CredentialRecordingProcess(CommandOutput(
        exit_code=1, stdout=stdout, stderr=b"",
    ))
    control = PublishedDoubletakeControl(
        process, resolution_profile, record=object(), authority=_RelayAuthority(),
    )
    result = asyncio.run(control.submit_credential(
        target(), CredentialPayload(
            value=SensitiveText("credential-malformed-negative-canary"),
            max_resolution=Size(width=1920, height=1080), attempt_id=ATTEMPT,
        ), SimpleNamespace(), dispatch_fence=lambda: Ok(value=None),
    ))
    assert isinstance(result, CredentialDispatchFailure)
    assert result.dispatch_state == "uncertain"
    assert result.reason == "malformed_reply"


def test_resolution_credential_runner_preserves_post_reply_authority_failure(
    resolution_profile,
):
    authority = _RelayAuthority()
    authority.confirmation = Err(error=diagnostic(ErrorCode.ownership_mismatch))
    process = _CredentialRecordingProcess(CommandOutput(
        exit_code=1,
        stdout=b'{"ok":false,"code":"invalid_input","error":"stale_start_options"}',
        stderr=b"",
    ))
    control = PublishedDoubletakeControl(
        process, resolution_profile, record=object(), authority=authority,
    )
    result = asyncio.run(control.submit_credential(
        target(), CredentialPayload(
            value=SensitiveText("credential-authority-canary"),
            max_resolution=Size(width=1920, height=1080), attempt_id=ATTEMPT,
        ), SimpleNamespace(), dispatch_fence=lambda: Ok(value=None),
    ))
    assert isinstance(result, CredentialDispatchFailure)
    assert result.dispatch_state == "acknowledged"
    assert result.error.code is ErrorCode.ownership_mismatch
    assert result.reply_at is not None and result.reply_accepted is False
```

Define `resolution_profile` in this module from the shared Task 5 target-resolution help loader, and keep `ATTEMPT` equal to the canonical opaque ID used by the other backend tests.

```python
ATTEMPT = "00000000-0000-4000-8000-000000000001"


@pytest.fixture
def resolution_profile():
    sender, ctl, tokens = load_target_resolution_help()
    return PublishedDoubletakeProfile(
        socket_path="/run/private/control.sock",
        features=features_from_help(sender, ctl, advertised=tokens),
    )
```

The fixed-negative decoder must distinguish structural or contradictory replies from well-formed fixed negatives before authority confirmation.

`code="invalid_input"` accepts only fixed `error` values `invalid_input`, `stale_start_options`, or `attempt_reused`. The latter two are well-formed snapshot or lifetime rejections and are decoded as `ErrorCode.invalid_input` with the fixed `Diagnostic.detail` set to the exact closed error string. A structurally malformed member, duplicate member, wrong type, or contradictory `ok`/exit/code/error combination is a malformed reply and remains `dispatch_state="uncertain"` with `reason="malformed_reply"`; it never becomes an acknowledged fixed negative. A structural connect control also sends the complete minimal negative envelope without target or attempt members and asserts `invalid_input`.

`cleanup_timeout` includes exact target and attempt for disconnect replies, `ok=false`, fixed error text, permitted negative ctl exit, and no `disconnect_outcome`. For the dedicated credential runner, the fixed response is complete only when its exact `ok`, `code`, `error`, and exit combination matches the closed table above. Accept either classification only for complete response objects with exact boolean `ok is False`, exact fixed code/error pair, and the cleanup target/attempt matching the request where those fields are part of the operation. Wrong types, unknown codes, contradictory exits, mismatched IDs, duplicate members, or malformed fields map to `dependency_incompatible` for ordinary control and to an uncertain `CredentialDispatchFailure` for `run_credential`, while invalid framing retains the existing process-failure classification. Return sanitized diagnostics and never retain free-form `error` text. Keep these branches ahead of `decode_disconnect`, `decode_status`, `_parse_ack`, generic rejection mapping, and the legacy credential rejection branch. Generic target-only negative responses retain their existing behavior.

Add the named tests `test_status_video_dimensions_decode_as_independent_optional_pairs`, `test_status_attempt_and_resolution_failures_are_typed`, `test_resolution_status_preserves_legacy_aggregate_projection`, and `test_resolution_disconnect_timeout_budget_is_nested`. In `tests/backend/test_contract.py::test_status_attempt_and_resolution_failures_are_typed`, explicitly assert that absent and malformed present stream IDs become `None`, a valid wrong token stays unchanged, and malformed failure IDs reject the response.

Add this raw-process regression in `tests/backend/test_control.py` using its declared `resolution_control` fixture. Both the mixed response and the malformed-only response must decode successfully. The exact row remains independently selectable, while the valid wrong token is preserved. The same malformed value in a failure record is a protocol error.

```python
@pytest.mark.asyncio
@pytest.mark.parametrize("raw_attempt", [
    None, True, 1, 1.5, [], {}, "", "contains space", "-leading", "é", "A" * 129,
], ids=["null", "bool", "int", "float", "list", "object", "empty", "space",
        "leading-punctuation", "non-ascii", "overlong"])
async def test_resolution_process_normalizes_only_malformed_stream_attempts(
    resolution_control, raw_attempt,
):
    control, process = resolution_control
    row = {
        "device": "Receiver", "device_ip": "192.0.2.10", "state": "streaming",
        "has_audio": False, "audio_muted": False,
        "attempt_id": raw_attempt, "video_width": 4000, "video_height": 2000,
    }
    document = {
        "ok": True, "state": "streaming", "device": "Receiver",
        "device_ip": "192.0.2.10", "has_audio": False, "audio_muted": False,
        "owner_token": "owner-token", "instance_uuid": str(UUID(int=9)),
        "socket_path": "/run/user/1000/private.sock", "protocol_version": "v1",
        "streams": [row, {**row, "attempt_id": ATTEMPT,
                          "video_width": 1280, "video_height": 720},
                    {**row, "attempt_id": "wrong-valid-attempt"}],
    }
    process.outputs = [output(json.dumps(document))]
    mixed = await control.request(
        BackendOperation.status, None, EmptyPayload(), context(),
    )
    assert isinstance(mixed, Ok), mixed
    assert mixed.value.streams[0].attempt_id is None
    assert mixed.value.streams[2].attempt_id == "wrong-valid-attempt"
    eligible = tuple(item for item in mixed.value.streams
                     if item.target == "192.0.2.10" and item.attempt_id == ATTEMPT)
    assert eligible == (mixed.value.streams[1],)
    assert eligible[0].video_size == Size(width=1280, height=720)

    document["streams"] = [row]
    process.outputs = [output(json.dumps(document))]
    malformed_only = await control.request(
        BackendOperation.status, None, EmptyPayload(), context(),
    )
    assert isinstance(malformed_only, Ok), malformed_only
    assert malformed_only.value.streams[0].attempt_id is None
    assert not any(item.attempt_id == ATTEMPT for item in malformed_only.value.streams)

    document["resolution_failures"] = [{
        "target": "192.0.2.10", "attempt_id": raw_attempt,
        "code": "resolution_unsupported",
    }]
    process.outputs = [output(json.dumps(document))]
    invalid_failure = await control.request(
        BackendOperation.status, None, EmptyPayload(), context(),
    )
    assert isinstance(invalid_failure, Err)
    assert invalid_failure.error.code is ErrorCode.dependency_incompatible
```

Add `UUID` from `uuid` to this test module's imports if absent.

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t7-red-XXXXXX)"`

Expected result: FAIL because optional size, attempt, failure, duplicate rejection, and typed disconnect decoding are absent.

### Step 2: Implement strict typed decoding

Use a duplicate-rejecting hook at the raw process boundary.

```python
def reject_duplicates(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON member")
        result[key] = value
    return result


@staticmethod
def _response_object(output: CommandOutput) -> object:
    try:
        return json.loads(
            output.stdout.decode("utf-8"),
            object_pairs_hook=reject_duplicates,
        )
    except (AttributeError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return None
```

Decode effective and actual dimension pairs independently. A pair is usable only when both exact integers are positive, even, and within 16384. Normalize a malformed optional pair to `None` for that stream. Never derive actual size from `source` or `effective_size`.

Add this stream-token decoder in `backend/contract.py` and use `attempt_id=_decode_stream_attempt_id(data.get("attempt_id"))` in `_decode_stream` before constructing `BackendStream`. Import `re` in that module.

```python
def _decode_stream_attempt_id(value: object) -> str | None:
    if type(value) is str and re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", value, flags=re.ASCII,
    ) is not None:
        return value
    return None
```

Omission and every malformed present value, including null, a bool, a number, a container, an empty or overlong string, whitespace, or non-ASCII text, become `None`. Never use `str(value)` or reject a usable status response solely for this optional stream member. Preserve a valid wrong token verbatim so it remains stale-attempt evidence. This normalization applies only to `BackendStream` decoding. `ResolutionFailure.__post_init__` and the failure-list decoder require an exact valid token and reject a malformed token with sanitized `Err(dependency_incompatible)`. Reject malformed failure containers, extra members, unknown codes, duplicate failure pairs, and duplicate members anywhere in the raw response.

Add `decode_disconnect` with exact target, attempt, outcome, `ok`, and process-exit consistency checks. Successful outcomes are `active_stopped`, `failure_acknowledged`, and `already_retired`. `attempt_mismatch` is a negative exact response and maps to `cleanup_timeout` at the adapter boundary. Malformed replies map to `dependency_incompatible`. Keep generic target-only disconnect decoding unchanged.

In the separate `PublishedDoubletakeControl.submit_credential` path, decode the same fixed negative table immediately after `_response_object` and before the existing `accepted`/generic receiver-rejected branch. A well-formed `invalid_input` reply with `error="stale_start_options"` or `error="attempt_reused"` still produces the existing acknowledged `CredentialDispatchFailure` with `ErrorCode.invalid_input`, fixed detail, `reply_at`, and `reply_accepted=False`. A well-formed cleanup-timeout reply produces the same acknowledged shape with `ErrorCode.cleanup_timeout`. Structural, duplicate, malformed, or contradictory replies remain uncertain. Run the existing final authority confirmation after decoding, and preserve its diagnostic if it fails.

### Step 3: Feed real Go traces through Python

Add a helper that reads `TRACE_JSON=` lines from Task 6 and feeds the resulting raw dictionaries through `decode_status`, `decode_disconnect`, and the adapter process-output path. Include the combined lost-reply/newer-attempt trace and a distinct unknown-ID trace. Keep fixture comments and trace metadata secret-free.

### Step 4: Verify decoder and process-boundary behavior

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py tests/backend/test_carried_target_resolution_patch.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t7-green-XXXXXX)"
```

Confirm duplicate top-level disconnect fields, duplicate `resolution_failures`, duplicate attempt and size members inside `streams[0]`, and duplicate members inside a failure object all fail before dictionary conversion. Confirm a unique canonical envelope decodes and legacy status aggregate projection remains unchanged.

### Step 5: Commit

```bash
git add src/airplay_linux/backend/contract.py src/airplay_linux/backend/control.py tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py tests/fixtures/backend/status-target-resolution-mixed.json tests/fixtures/backend/disconnect-target-resolution-replies.json
git commit -m "feat(backend): decode correlated attempts and encoded-size evidence"
```

## Task 8: Implement capped transport readiness and exact observation selection

**Implementer tier:** Capable

**Lane/category:** Python transport / readiness ownership

**Dependencies:** Task 7

**Files:**

- Modify: `src/airplay_linux/transport/doubletake.py:1-260,362-535,753-1420,1500-1750` (the `start_stream` signature lines 749-752 are owned and committed by Task 3)
- Test: `tests/transport/test_doubletake.py`

**Interfaces:**

- Consumes: `MirrorVideoPolicy`, `RelayStartOptions`, `CredentialRequest`, `BackendStream`, `ResolutionFailure`, `StatusReply`, `ConnectPayload`, `CredentialPayload`, and `DisconnectPayload` from earlier tasks. In decoded `BackendStream`, `attempt_id=None` covers both missing and malformed present identity without coercion. Valid wrong tokens remain distinct. Malformed failure records have already failed protocol decoding.
- Produces: `_observe_credential_request` snapshots the retained `MirrorVideoPolicy` and original attempt ID into `RelayStartOptions` before emitting the prompt.
- Produces: a private pure selector `select_target_observation(status: StatusReply, target: str, attempt_id: str | None) -> TargetObservation` that performs no verification, cleanup, acknowledgement, actor mutation, or diagnostic publication.
- Produces: `TargetObservation.exact_rows`, `matching_failures`, `same_target_stale_rows`, and `foreign_rows` as typed tuples.
- Produces: `_await_connecting_stream(stream: _Stream) -> Result[BackendStream]`.
- Produces: `_claim_streaming_readiness(self, stream: _Stream, observation: BackendStream | None = None) -> Err | None`.
- Produces: capped `start_stream` refusal before `_Stream` allocation when `target_resolution` is unproved, and capped final handles with `video_size` from one exact current observation.

### Step 1: Add red readiness and ownership tests

Add these exact tests to `tests/transport/test_doubletake.py`.

In capped test cases, extend `Harness.factory` to set each returned `Control.profile_features = self.features`. Extend `Control.request`'s connect branch to record `payload.attempt_id` and, only for capped connects, seed its default current row with that attempt and a valid smaller `video_size`. Keep explicit queued status responses authoritative over the default. The default uncapped fixtures keep their current status shapes. Define the actual helper here.

```python
def resolution_harness(tmp_path, *, source_verifier=None):
    features = {"target_resolution": True}
    if source_verifier is not None:
        features.update(source_reporting=True, source_reporting_complete=True)
    h = Harness(tmp_path, source_verifier=source_verifier, **features)
    h.control.profile_features = h.features
    return h
```


`Control.request` computes gates with `(operation, receiver.receiver_id if receiver is not None else None)`. Status calls pass `receiver=None`, so install status gates at `(BackendOperation.status, None)`. Queue the next typed status before advancing the scheduler. Call `h.scheduler.advance(SOURCE_POLL_INTERVAL)` and then `await asyncio.sleep(0)` at each polling barrier before asserting the next status observation.

Use `resolution_status(receiver, state, attempt_id, *, video_width=None, video_height=None, source=None) -> StatusReply` to build one row with those exact typed members and a matching aggregate `device`/`target` for streaming or no aggregate device/target for connecting. Keep the `TargetObservation` selection separate from a `BackendStream` selected from its `exact_rows`.

```python
def resolution_status(receiver, state, attempt_id, *, video_width=None, video_height=None, source=None):
    row = BackendStream(
        device="Receiver", target=receiver.canonical_host, state=state,
        has_audio=False, audio_muted=False, source=source, attempt_id=attempt_id,
        video_size=(None if video_width is None or video_height is None else
                    Size(width=video_width, height=video_height)),
    )
    return StatusReply(
        state=state, device=None if state == "connecting" else "Receiver",
        target=None if state == "connecting" else receiver.canonical_host,
        has_audio=False, audio_muted=False, needs_credential=False,
        credential_kind=None, streams=(row,),
    )


@pytest.mark.asyncio
async def test_capped_readiness_requires_current_attempt_and_encoded_size(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    h.control.results[BackendOperation.status].extend([
        Ok(value=resolution_status(h.a, "connecting", str(ctx.operation_id))),
        Ok(value=resolution_status(h.a, "streaming", str(ctx.operation_id))),
        Ok(value=resolution_status(
            h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
            source=BackendSource(
                type=1, width=1920, height=1080, x=0, y=0, has_position=True,
            ),
        )),
    ])
    pending = asyncio.create_task(h.start(
        receiver=h.a, ctx=ctx,
        mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    for _ in range(100):
        await asyncio.sleep(0)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await asyncio.sleep(0)
        if pending.done():
            break
    result = await pending
    assert isinstance(result, Ok)
    assert result.value.video_size == Size(width=1280, height=720)
    ready = next(event for event in reversed(h.events) if event.kind is TransportEventKind.ready)
    assert ready.stream == result.value


@pytest.mark.asyncio
async def test_capped_status_selection_is_target_local(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    foreign = BackendStream(
        device="Other", target=h.b.canonical_host, state="pin_required",
        has_audio=False, audio_muted=False, attempt_id="foreign-attempt",
        video_size=Size(width=4000, height=2000), credential_kind="pin",
    )
    exact = BackendStream(
        device="Receiver", target=h.a.canonical_host, state="streaming",
        has_audio=False, audio_muted=False, attempt_id=str(ctx.operation_id),
        video_size=Size(width=1280, height=720),
    )
    def status_with_foreign_rows(*rows):
        return StatusReply(
            state="pin_required", device="Other", target=h.b.canonical_host,
            has_audio=False, audio_muted=False, needs_credential=True,
            credential_kind="pin", streams=rows,
        )

    foreign_only = status_with_foreign_rows(foreign)
    foreign_and_exact = status_with_foreign_rows(foreign, exact)
    h.control.results[BackendOperation.status].extend([
        Ok(value=foreign_only), Ok(value=foreign_and_exact),
    ])
    pending = asyncio.create_task(h.start(receiver=h.a, ctx=ctx, mirror_video_policy=policy))
    for _ in range(100):
        await asyncio.sleep(0)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await asyncio.sleep(0)
        if pending.done():
            break
    result = await pending
    assert isinstance(result, Ok), result
    assert result.value.video_size == Size(width=1280, height=720)
    assert len(h.control.calls(BackendOperation.status)) == 2
    assert not any(event.kind is TransportEventKind.failed for event in h.events)
```

Add the following transport regressions to `tests/transport/test_doubletake.py`. Add `SOURCE_TIMEOUT` and `STATUS_FAILURE_BUDGET` to its imports from `airplay_linux.transport.doubletake`. Decode the malformed samples from JSON before queuing them so normalization is exercised at its actual boundary.

```python
def decoded_attempt_sample(receiver, raw_attempt, *, exact_attempt=None):
    row = {
        "device": "Receiver", "device_ip": receiver.canonical_host,
        "state": "streaming", "has_audio": False, "audio_muted": False,
        "attempt_id": raw_attempt, "video_width": 4000, "video_height": 2000,
    }
    rows = [row]
    if exact_attempt is not None:
        rows.append({**row, "attempt_id": exact_attempt,
                     "video_width": 1280, "video_height": 720})
    decoded = decode_status(json.dumps({
        "ok": True, "state": "streaming", "device": "Receiver",
        "device_ip": receiver.canonical_host, "has_audio": False,
        "audio_muted": False, "streams": rows,
    }))
    assert isinstance(decoded, StatusReply), decoded
    assert decoded.streams[0].attempt_id is None
    return decoded


@pytest.mark.asyncio
async def test_capped_malformed_stream_row_cannot_hide_valid_exact_row(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    mixed = decoded_attempt_sample(h.a, True, exact_attempt=str(ctx.operation_id))
    h.control.results[BackendOperation.status].append(Ok(value=mixed))
    result = await h.start(
        receiver=h.a, ctx=ctx,
        mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert isinstance(result, Ok), result
    assert result.value.video_size == Size(width=1280, height=720)
    assert h.control.calls(BackendOperation.disconnect) == []
    assert len(h.control.calls(BackendOperation.status)) == 1


@pytest.mark.asyncio
async def test_capped_malformed_stream_attempt_is_progress_until_shared_deadline(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    malformed_only = decoded_attempt_sample(h.a, {"attempt": str(ctx.operation_id)})
    h.control.results[BackendOperation.status].extend(
        Ok(value=malformed_only) for _ in range(STATUS_FAILURE_BUDGET + 2)
    )
    pending = asyncio.create_task(h.start(
        receiver=h.a, ctx=ctx,
        mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    await _drain_transport()
    assert not pending.done()
    stream = h.transport._streams[ctx.transport_lease_id]
    assert stream.verification_deadline is None
    for _ in range(STATUS_FAILURE_BUDGET + 1):
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()
        assert not pending.done() and stream.verification_deadline is None
        assert h.control.calls(BackendOperation.disconnect) == []
    h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id),
    )))
    h.control.results[BackendOperation.status].extend(
        Ok(value=malformed_only) for _ in range(100)
    )
    h.scheduler.advance(SOURCE_POLL_INTERVAL)
    await _drain_transport()
    deadline = stream.verification_deadline
    assert deadline == h.clock.now() + SOURCE_TIMEOUT
    for _ in range(STATUS_FAILURE_BUDGET + 1):
        before = len(h.control.calls(BackendOperation.status))
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()
        assert len(h.control.calls(BackendOperation.status)) == before + 1
        assert not pending.done()
        assert stream.verification_deadline == deadline
        assert h.control.calls(BackendOperation.disconnect) == []
        assert not any(event.kind is TransportEventKind.ready for event in h.events)
    h.scheduler.advance(deadline - h.clock.now())
    await _drain_transport()
    assert pending.done()
    assert_error(await pending, ErrorCode.unsupported_mode)
    assert stream.released and ctx.transport_lease_id not in h.transport._streams
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == 1
    assert calls[0]["payload"]["attempt_id"] == str(ctx.operation_id)
    assert calls[0]["payload"]["resolution_failure_ack"] is True
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
```

The initial malformed-ID-only samples remain progress without starting a verification deadline, including after more samples than the protocol failure budget. The first exact streaming sample then starts the shared deadline. All following samples again contain only a malformed-ID row, which remains valid non-certifying progress even though its dimensions are oversized. They cannot create an early refusal, a new deadline, or a protocol-read failure. The original shared deadline produces the terminal resolution refusal and exact cleanup.

Add the named tests `test_capped_start_retains_policy_and_original_attempt_in_connect`, `test_capped_duplicate_matching_rows_refuse_among_unrelated_streams`, `test_capped_oversize_and_stale_attempt_refuse_without_ready`, `test_capped_resolution_failure_is_consumed_by_exact_owner`, `test_capped_readiness_and_source_share_one_absolute_deadline`, `test_capped_readiness_rechecks_every_owner_after_await`, `test_capped_final_handle_is_identical_in_ready_result_and_cleanup`, `test_capped_credential_resume_repeats_start_options`, `test_capped_credential_resume_rejects_corrupted_prompt_snapshot_without_credential_io`, and `test_auto_profiles_keep_existing_argv_readiness_and_cleanup`. Add `test_capped_credential_resume_repeats_start_options` with the existing `_pin_required_status`, `_original_daemon`, `context`, and `Control.submit_credential` seams from `tests/transport/test_doubletake.py`.

```python
@pytest.mark.asyncio
async def test_capped_credential_resume_repeats_start_options(tmp_path):
    h = Harness(tmp_path, target_resolution=True, credential_relay=True, target_volume=True)
    h.control.profile_features = h.features
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    handle = await h.handle(mirror_video_policy=policy)
    stream = h.transport._streams[handle.lease_id]
    pin_status = _pin_required_status(h.a).value
    pin_row = replace(pin_status.streams[0], attempt_id=str(handle.start_operation_id))
    h.transport._observe_credential_request(stream, replace(pin_status, streams=(pin_row,)))
    prompt = stream.credential_request
    assert prompt is not None
    assert prompt.start_options.mirror_video_policy == policy
    assert prompt.start_options.attempt_id == str(handle.start_operation_id)
    seen = {}

    async def submit(destination, payload, operation, *, dispatch_fence):
        seen.update(target=destination, payload=payload, context=operation, fence=dispatch_fence)
        return CredentialSubmissionReply(reply_at=3.5, accepted=True)

    h.control.submit_credential = submit
    submission = replace(
        stream.context, operation_id=OperationId(UUID(int=77)),
        marker_generation=1, owner_daemon=_original_daemon(h.registry.record),
    )
    fence = lambda: Ok(value=None)
    result = await h.transport.submit_credential(
        h.a, SensitiveText("transport-submit-canary"), submission, dispatch_fence=fence,
    )
    assert isinstance(result, Ok)
    assert seen["payload"].max_resolution == policy.max_size
    assert seen["payload"].attempt_id == str(handle.start_operation_id)
    assert seen["context"].operation_id == submission.operation_id
    assert submission.operation_id != handle.start_operation_id


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupted_field", ["mirror_video_policy", "attempt_id"])
async def test_capped_credential_resume_rejects_corrupted_prompt_snapshot_without_credential_io(
    tmp_path, corrupted_field,
):
    h = Harness(tmp_path, target_resolution=True, credential_relay=True, target_volume=True)
    h.control.profile_features = h.features
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    handle = await h.handle(mirror_video_policy=policy)
    stream = h.transport._streams[handle.lease_id]
    pin_status = _pin_required_status(h.a).value
    pin_row = replace(pin_status.streams[0], attempt_id=str(handle.start_operation_id))
    h.transport._observe_credential_request(stream, replace(pin_status, streams=(pin_row,)))
    request = stream.credential_request
    assert request is not None
    corrupted = (
        MirrorVideoPolicy()
        if corrupted_field == "mirror_video_policy"
        else "00000000-0000-4000-8000-000000000099"
    )
    stream.credential_request = replace(
        request,
        start_options=replace(request.start_options, **{corrupted_field: corrupted}),
    )
    calls = []

    async def forbidden_submit(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("credential I/O occurred after a stale prompt snapshot")

    h.control.submit_credential = forbidden_submit
    submission = replace(
        stream.context, operation_id=OperationId(UUID(int=78)),
        marker_generation=1, owner_daemon=_original_daemon(h.registry.record),
    )
    result = await h.transport.submit_credential(
        h.a, SensitiveText("stale-prompt-canary"), submission,
        dispatch_fence=lambda: Ok(value=None),
    )
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.stale_event
    assert calls == []
```


Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/transport/test_doubletake.py -k 'capped or auto_profiles' -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t8-red-XXXXXX)"`

Expected result: FAIL because `_Stream` has no policy or attempt state and readiness accepts target-only streaming rows.

In `Control.__init__`, add `active_attempts: dict[str, str] = {}`. On a default capped connect, store its exact canonical target and `payload.attempt_id` in that map. On a default status response, use `attempt_id=self.active_attempts.get(target)` and the seeded valid smaller encoded size for each capped row. Before the historical target-only disconnect branch in `Control.request`, add the capped path that removes only a matching `active_attempts[receiver.canonical_host]`, then returns `Ok(value=DisconnectReply(target=receiver.canonical_host, attempt_id=payload.attempt_id, outcome="active_stopped"))`. An absent or different active attempt returns `Err(cleanup_timeout)` without removing any stream. Scripted queued replies continue to return first and can model timeout, lost reply, mismatch, or `already_retired`. A scripted A receipt cannot remove B. This test seam permits Task 8's own refusal/cleanup tests to pass independently. The recording call remains before any receipt handling so an incorrect payload is always observable.

### Step 2: Add exact observation selection and stream state


Define the pure result before the transport class.

```python
@dataclass(frozen=True, kw_only=True)
class TargetObservation:
    exact_rows: tuple[BackendStream, ...]
    matching_failures: tuple[ResolutionFailure, ...]
    same_target_stale_rows: tuple[BackendStream, ...]
    foreign_rows: tuple[BackendStream, ...]


def select_target_observation(
    status: StatusReply, target: str, attempt_id: str | None,
) -> TargetObservation:
    rows = tuple(item for item in status.streams if item.target == target)
    if attempt_id is None:
        return TargetObservation(
            exact_rows=rows,
            matching_failures=(),
            same_target_stale_rows=(),
            foreign_rows=tuple(item for item in status.streams if item.target != target),
        )
    exact_rows = tuple(item for item in rows if item.attempt_id == attempt_id)
    stale_rows = tuple(item for item in rows if item.attempt_id not in (None, attempt_id))
    return TargetObservation(
        exact_rows=exact_rows,
        matching_failures=tuple(
            item for item in status.resolution_failures
            if item.target == target and item.attempt_id == attempt_id
        ),
        same_target_stale_rows=stale_rows,
        foreign_rows=tuple(item for item in status.streams if item.target != target),
    )
```

Extend `_Stream` with `mirror_video_policy`, `attempt_id`, `readiness_observation`, `verification_deadline`, and `resolution_error`. Set the attempt once from `str(context.operation_id)` for a capped start and never replace it with a credential or Stop operation. The initial connect construction is in `src/airplay_linux/transport/doubletake.py:1194-1199`; update this actual range to forward `max_resolution=stream.mirror_video_policy.max_size` and `attempt_id=stream.attempt_id`. In `_observe_credential_request` at `:861`, construct `RelayStartOptions` with `mirror_video_policy=stream.mirror_video_policy` and `attempt_id=stream.attempt_id` in addition to the existing audio and volume fields, then assert those two fields on the emitted `CredentialRequest` before submission. Credential payload construction is at `:1344-1350`; before constructing that payload or calling the credential control, compare both `request.start_options.mirror_video_policy` and `request.start_options.attempt_id` with the retained stream fields. If either differs, return `Err(diagnostic(ErrorCode.stale_event))` without credential process or control I/O. On equality, build `CredentialPayload(max_resolution=stream.mirror_video_policy.max_size, attempt_id=stream.attempt_id, ...)` from the retained stream, independently of the volume gate. For credential resume, keep the original cap and attempt unchanged. Refuse a non-auto policy on `VirtualOutputSource` before I/O.

The acquisition readiness owner uses this complete adapter from the pure selection to one typed row. Keep it as a private method on `DoubleTakeTransport`, and call it from `_await_connecting_stream` after freshness checks. The credential observer continues to call only the pure `select_target_observation`.

```python
def _select_readiness_row(
    self, stream: _Stream, status: StatusReply,
) -> Result[BackendStream | None]:
    selection = select_target_observation(status, stream.target.canonical_host, stream.attempt_id)
    if selection.matching_failures:
        return _failure(ErrorCode.unsupported_mode)
    if len(selection.exact_rows) > 1:
        return _failure(ErrorCode.unsupported_mode)
    if selection.exact_rows:
        return Ok(value=selection.exact_rows[0])
    if selection.same_target_stale_rows:
        return _failure(ErrorCode.unsupported_mode)
    return Ok(value=None)
```

`Ok(None)` means progress and cannot publish ready. An `Err` exits through the task's exact cleanup branch. `Ok(BackendStream)` supplies the only row eligible for state, cap, and source checks. This method performs no polling, cleanup, acknowledgement, or actor mutation.

### Step 3: Refactor readiness around the exact current row

Use the required helper signatures. The loop calls `_select_readiness_row(stream, status)` after each status-result freshness check, then handles `Err`, `Ok(None)`, or `Ok(selected_row)` exactly as defined in this task. Inside that method, `selection = select_target_observation(status, stream.target.canonical_host, stream.attempt_id)` is the single production selection statement. If `selection.matching_failures` is nonempty, the readiness owner stores the fixed `unsupported_mode` diagnostic and exits through exact capped cleanup. If `len(selection.exact_rows) > 1`, refuse duplicate exact evidence. If there is no exact row and `selection.same_target_stale_rows` contains a valid different attempt token, refuse stale-attempt evidence with the target-local resolution diagnostic after the existing identity checks. If there is one exact row, it takes precedence over old rows for that target. With zero exact rows and no valid stale-attempt evidence, continue within the existing handshake or permission budget. Foreign-only rows and missing-ID same-target rows do not start the verification deadline and cannot themselves cause a resolution refusal. Never inspect a foreign size, credential state, or failure for a decision about this start.

With exactly one row, bind `selected_row = selection.exact_rows[0]`. Only `selected_row.state == "streaming"` starts `stream.verification_deadline`, exactly once. A selected `pin_required` row can create only its own credential request. A selected `connecting` row remains progress. A selected streaming row with missing or malformed `video_size` waits within the same absolute deadline. An oversized exact pair refuses immediately. A smaller exact pair proceeds to source verification. If source verification consumes later status, select again and bind a new exact selected row. The final row must be exact target, exact attempt, streaming, size-valid, source-valid, and before the original deadline.

Refuse when an exact failure exists, duplicate exact rows exist, valid same-target stale-attempt evidence is the only target observation, the selected exact size is oversized, source verification refuses, or the applicable deadline expires. Zero-row/foreign-only samples without valid stale-attempt evidence are progress within that deadline. Bound each status and verifier await by remaining monotonic time. Recheck target, endpoint generation, daemon object and instance, original operation/session/trust generations, lease, cancellation, abandonment, and handoff before and after every await.

`_await_connecting_stream(stream)` returns the final selected `BackendStream`, not a `TargetObservation`. `_claim_streaming_readiness(stream, selected_row)` consumes that typed row and performs final current-owner, source, deadline, and size checks. It stores `stream.readiness_observation = selected_row`, then finalizes `stream.handle = replace(stream.handle, video_size=selected_row.video_size)`, sets ready, and emits ready without an intervening await. The event and returned handle are equal. No later telemetry mutates the handle.

After all owner, source, state, and deadline checks, construct the existing `SourceVerificationPayload` and finalize `source_connector` through the current verified-source path. In the capped branch, bind `selected_row` to the verified `BackendStream` argument and use this adjacent publication sequence with no intervening await. This exact statement sequence is the Task 14 source anchor.

```python
stream.readiness_observation = selected_row
stream.handle = replace(stream.handle, video_size=selected_row.video_size)
stream.ready = True
self._emit(stream, TransportEventKind.ready, payload)
```

Return acquisition success with that same finalized `stream.handle`. The separate auto branch keeps historical readiness and optional telemetry behavior without a new polling requirement. The published handle's equality fields are never changed later.

The acquisition/error boundary in this task also implements the capped cleanup foundation needed by its own readiness tests. For every capped failure after connect dispatch, `_stop_owned` sends `DisconnectPayload(attempt_id=stream.attempt_id, resolution_failure_ack=True)` using the original Start ID. It accepts only a typed `DisconnectReply` for the exact canonical target and exact original attempt with `active_stopped`, `failure_acknowledged`, or `already_retired`. Do not check target-wide absence. Any mismatch, malformed reply, uncertainty, or failed final owner confirmation returns `cleanup_timeout` and retains `_streams` and retired ownership. Auto retains `EmptyPayload` and its current decoder. Matching asynchronous `resolution_unsupported`, local size/source timeout, cancellation, Stop, and credential failure all reach this same capped branch. A confirmed failure returns stored `unsupported_mode` only after acknowledgement. Task 9 adds the multi-request/lost-reply state-machine proof and retry matrix on top of this behavior.

### Step 4: Verify capped and auto readiness

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/transport/test_doubletake.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t8-green-XXXXXX)"
```

Confirm auto profiles preserve their existing argv and do not start new resolution polling. Confirm foreign malformed, oversized, credential, and failure rows never refuse the requested target. Confirm missing capability returns `unsupported_operation` before `_streams` changes or process calls.

### Step 5: Commit

```bash
git add src/airplay_linux/transport/doubletake.py tests/transport/test_doubletake.py
git commit -m "feat(transport): require correlated encoded-size readiness"
```

## Task 9: Implement attempt-aware cleanup, acknowledgement, and idempotency

**Implementer tier:** Capable

**Lane/category:** Python transport / cleanup ownership

**Dependencies:** Task 8

**Files:**

- Modify: `src/airplay_linux/transport/doubletake.py:362-535,1230-1410,1680-1750`
- Test: `tests/transport/test_doubletake.py`
- Test: `tests/session/test_stop_matrix.py`
- Test: `tests/session/test_shutdown.py`

**Interfaces:**

- Consumes: `_Stream.attempt_id`, `StreamHandle.start_operation_id`, `DisconnectPayload`, `DisconnectReply`, and the exact target registry cleanup fence.
- Consumes: `resolution_harness(tmp_path, *, source_verifier=None) -> Harness`, `resolution_status(receiver, state, attempt_id, *, video_width=None, video_height=None, source=None) -> StatusReply`, and `_drain_transport() -> None` from the transport test module. `Harness.start(receiver=None, source=None, ctx=None, enabled=True, **kwargs)` forwards the policy keyword. `Control.results[operation]` is a FIFO deque, `Control.gates[(operation, receiver_id_or_None)]` holds one `Gate`, and `Control.calls(operation)` returns redacted payload/context mappings.
- Consumes: public `DoubleTakeTransport.stop_stream(handle, context)`, `update_target(target, receiver_id)`, and `shutdown()` methods. Existing `DaemonRecovery(deps: ManagerDeps).recover(instance: InstanceId | None) -> Result[DaemonRecord]` invokes the injected `deps.restart_daemon`. `SessionManager.dispatch(Start | Stop | RetryCleanup)` and `drain()` drive the actor cleanup case through `build_lifecycle_handlers(deps)`.
- Produces: attempt-aware cleanup for Stop, Cancel, abandonment, source refusal, local readiness timeout, asynchronous resolution refusal, endpoint retirement, daemon recovery, and credential failure.
- Produces: exact acceptance of `active_stopped`, `failure_acknowledged`, and `already_retired` for the original pair.
- Produces: `cleanup_timeout` for mismatch, malformed, uncertain, wrong-daemon, wrong-target, or failed-authority outcomes while retaining the original local obligation.
- Produces: no target-wide absence check for a capped attempt and no fallback to target-only disconnect.

### Step 1: Add red cleanup tests

Add `SOURCE_TIMEOUT` to the existing imports from `airplay_linux.transport.doubletake` in `tests/transport/test_doubletake.py`.

```python
async def start_capped(h, receiver, ctx):
    row = BackendStream(
        device="Receiver", target=receiver.canonical_host, state="streaming",
        has_audio=False, audio_muted=False, attempt_id=str(ctx.operation_id),
        video_size=Size(width=1280, height=720),
    )
    h.control.results[BackendOperation.status].append(Ok(value=StatusReply(
        state="streaming", device="Receiver", target=receiver.canonical_host,
        has_audio=False, audio_muted=False, needs_credential=False,
        credential_kind=None, streams=(row,),
    )))
    result = await h.start(
        receiver=receiver, ctx=ctx,
        mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert isinstance(result, Ok), result
    return result.value


def stop_context_for(handle):
    return replace(
        context(), operation_id=OperationId(UUID(int=99)),
        session_generation=1, endpoint_generation=handle.endpoint_generation,
        transport_lease_id=handle.lease_id,
    )


async def hold_capped_start(h, receiver, ctx):
    gate = Gate()
    h.control.gates[(BackendOperation.status, None)] = gate
    pending = asyncio.create_task(h.start(
        receiver=receiver, ctx=ctx,
        mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    await asyncio.wait_for(gate.entered.wait(), timeout=2)
    return pending, gate
```

Add `test_capped_cleanup_uses_start_attempt_for_every_exit` with the nine exact parameter IDs below. Use the test-local helpers and branches in this task. Add imports for `Start`, `Stop`, and `RetryCleanup` from `domain.messages`, `Mode`, `StartRequest`, and `TransportState` from `domain.resources`, `SessionManager` from `session.engine`, `build_lifecycle_handlers` from `session.mirror`, `DaemonRecovery` from `session.reconnect`, and `SessionRig` from `session.testing`. `ResolutionFailure` and `DisconnectReply` come from `backend.contract`.

Each direct transport case verifies provider cleanup state without installing an actor. The `retry-cleanup` case binds the real transport to a real SessionManager and verifies actor cleanup as well. Do not manufacture a direct `_stop_owned` call. Cancellation uses the public pending acquisition task. Abandonment cancels the waiter from the ready callback and therefore exercises cleanup of the completed acquisition. Recovery uses the public recovery authority with a fake restart dependency that first calls the real transport's `shutdown()` while its old daemon remains controllable. A daemon-exit notice would fence control immediately and belongs in the separate unproved-old-daemon refusal test.

| Parameter ID | Trigger and scripted observations | Barrier and expected disconnect journal | Final state |
| --- | --- | --- | --- |
| `stop` | One exact 1280x720 streaming row, then `stop_stream(handle, stop_context_for(handle))`. Default exact active-stop receipt. | Await Start result, await Stop result. Exactly one disconnect with later Stop context and original Start payload ID. | Released provider handle, no retained stream, exact stopped event. |
| `retry-cleanup` | Actor `Start`, default exact-sized row, actor `Stop` with queued `Err(transport_failed)`, then actor `RetryCleanup` with exact `already_retired` receipt. | Drain until actor exposes cleanup timeout, assert one retained handle. Drain after RetryCleanup. Two disconnects using the same original attempt and a cleanup command context distinct from Start. | Actor Idle with no stream/source/pending resources or cleanup barrier. Provider released. |
| `cancel` | Hold the first status at `(status, None)`, cancel and await the pending Start, then release an exact-sized row. Default exact receipt. | Await status gate entry before cancellation. Drain until stopped. One disconnect in the original Start context. | No ready, released provider handle, cancelled public waiter. |
| `abandon` | Queue one exact-sized row. A ready subscriber cancels the pending Start waiter before delivery of its completed result. Default exact receipt. | Await cancellation, then drain until stopped. One ready event precedes one stopped event. One disconnect in the original Start context. | Completed acquisition was abandoned and released. No retained cleanup obligation. |
| `source-refusal` | Exact-sized row with complete physical source geometry. `SourceVerifier.verify` returns `Err(unsupported_source)`. Default exact receipt. | Await pending result and stopped event after the verifier call. One disconnect in the original Start context. | `unsupported_source`, no ready, exact provider release. |
| `readiness-timeout` | Queue 100 exact-attempt streaming rows without `video_size`. Default exact receipt. | Wait for the first shared verification deadline, advance fake time to that deadline, drain. One disconnect in the original Start context. | `unsupported_mode`, no ready, exact provider release. |
| `resolution-refusal` | Queue idle status with one exact `ResolutionFailure`, then exact `failure_acknowledged` disconnect receipt. | Await result and stopped event. One disconnect in the original Start context. | `unsupported_mode` after acknowledgement, no ready, no retained local obligation. |
| `endpoint-retirement` | Hold status, then `update_target(target("a", endpoint_generation=2, address="192.0.2.77"), h.a.receiver_id)`. Release the old exact-sized row. Default exact receipt for the old target. | Await status gate before replacement, drain after release. One disconnect to the original address in the original Start context. | `stale_target`, no ready, old lease released, new endpoint remains current. |
| `daemon-recovery` | Exact-sized Start, then `DaemonRecovery.recover(old_instance)` with restart dependency calling transport `shutdown()` and returning `daemon(10)`. Default exact receipt. | Hold disconnect and assert registry shutdown has not run. Release the gate, then await recovery. One old-daemon disconnect in the original Start context. | Old stream released, old control closed, fake registry shutdown once, recovery returns the replacement record. |

Use these helpers before the parameterized test. `until_cleanup` yields only the event loop and asserts its condition within a bounded number of turns. Fake time advances only at the specified readiness deadline.

```python
async def until_cleanup(predicate):
    for _ in range(400):
        if predicate():
            return
        await asyncio.sleep(0)
    assert predicate(), "cleanup barrier did not settle"


async def actor_with_capped_transport(h, policy):
    rig = SessionRig()
    for subscription in rig.manager._subscriptions:
        subscription.close()
    rig.transport, rig.capture = h.transport, h.capture
    rig.clock, rig.scheduler, rig.fences = h.clock, h.scheduler, h.fences
    rig.deps = replace(
        rig.deps, transport=h.transport, capture=h.capture,
        clock=h.clock, scheduler=h.scheduler, fences=h.fences,
        mirror_video_policy=policy,
    )
    rig.manager = SessionManager(rig.deps, build_lifecycle_handlers(rig.deps))
    rig.discovery.add_target(h.a)
    await rig.manager.dispatch(Start(
        receiver_id=h.a.receiver_id,
        request=StartRequest(mode=Mode.MIRROR, source=h.source,
                             audio=AudioPolicy(enabled=False)),
    ))
    for _ in range(100):
        await rig.manager.drain()
        state = rig.manager.snapshot(h.a.receiver_id)
        if state.stream is not None:
            return rig, state.stream
        await asyncio.sleep(0)
    raise AssertionError("actor did not adopt capped transport handle")


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_path", [
    "stop", "retry-cleanup", "cancel", "abandon", "source-refusal",
    "readiness-timeout", "resolution-refusal", "endpoint-retirement", "daemon-recovery",
], ids=[
    "stop", "retry-cleanup", "cancel", "abandon", "source-refusal",
    "readiness-timeout", "resolution-refusal", "endpoint-retirement", "daemon-recovery",
])
async def test_capped_cleanup_uses_start_attempt_for_every_exit(tmp_path, exit_path):
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    verifier = (SourceVerifier(Err(error=diagnostic(ErrorCode.unsupported_source)))
                if exit_path == "source-refusal" else None)
    h = resolution_harness(tmp_path, source_verifier=verifier)
    ctx = context()
    actor = None
    expected_calls = 1
    expect_ready = exit_path in {"stop", "retry-cleanup", "abandon", "daemon-recovery"}

    def exact_status():
        return resolution_status(
            h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        )

    if exit_path == "retry-cleanup":
        actor, handle = await actor_with_capped_transport(h, policy)
        stream = h.transport._streams[handle.lease_id]
        ctx = stream.context
        h.control.results[BackendOperation.disconnect].append(
            Err(error=diagnostic(ErrorCode.transport_failed)),
        )
        await actor.manager.dispatch(Stop(receiver_id=h.a.receiver_id))
        for _ in range(100):
            await actor.manager.drain()
            blocked = actor.manager.snapshot(h.a.receiver_id)
            if blocked.cleanup_pending and blocked.last_error is not None:
                break
            await asyncio.sleep(0)
        assert blocked.cleanup_pending and blocked.last_error.code is ErrorCode.cleanup_timeout
        assert blocked.stream == handle and not stream.released
        assert len(h.control.calls(BackendOperation.disconnect)) == 1
        assert h.transport._streams[handle.lease_id] is stream
        h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
            target=h.a.canonical_host, attempt_id=str(handle.start_operation_id),
            outcome="already_retired",
        )))
        await actor.manager.dispatch(RetryCleanup(receiver_id=h.a.receiver_id))
        for _ in range(100):
            await actor.manager.drain()
            if not actor.manager.snapshot(h.a.receiver_id).cleanup_pending:
                break
            await asyncio.sleep(0)
        final = actor.manager.snapshot(h.a.receiver_id)
        assert not final.cleanup_pending
        assert final.stream is None and final.physical_source is None
        assert final.transport is TransportState.Idle
        assert actor.manager.pending_resources(h.a.receiver_id) == ()
        expected_calls = 2
    elif exit_path in {"stop", "daemon-recovery"}:
        handle = await start_capped(h, h.a, ctx)
        stream = h.transport._streams[handle.lease_id]
        if exit_path == "stop":
            assert isinstance(await h.transport.stop_stream(handle, stop_context_for(handle)), Ok)
        else:
            dependencies = SessionRig()
            for subscription in dependencies.manager._subscriptions:
                subscription.close()

            async def restart_old_daemon():
                cleaned = await h.transport.shutdown()
                assert isinstance(cleaned, Ok), cleaned
                return Ok(value=daemon(10))

            recovery = DaemonRecovery(replace(dependencies.deps, restart_daemon=restart_old_daemon))
            disconnect_gate = Gate()
            h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = disconnect_gate
            recovered = asyncio.create_task(recovery.recover(handle.daemon_instance_uuid))
            await asyncio.wait_for(disconnect_gate.entered.wait(), timeout=2)
            assert h.registry.shutdown_calls == 0 and not stream.released
            disconnect_gate.release()
            result = await recovered
            assert isinstance(result, Ok) and result.value.instance_uuid == daemon(10).instance_uuid
            assert h.registry.shutdown_calls == 1 and h.registry.restart_calls == 0
            assert h.control.closed and h.transport._closed
    elif exit_path in {"cancel", "endpoint-retirement"}:
        pending, gate = await hold_capped_start(h, h.a, ctx)
        stream = h.transport._streams[ctx.transport_lease_id]
        handle = stream.handle
        assert handle is not None
        if exit_path == "cancel":
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
        else:
            replacement = target("a", endpoint_generation=2, address="192.0.2.77")
            h.transport.update_target(replacement, h.a.receiver_id)
        gate.release(Ok(value=exact_status()))
        if exit_path == "endpoint-retirement":
            assert_error(await pending, ErrorCode.stale_target)
            assert isinstance(h.transport._targets.require_current(replacement), Ok)
        await until_cleanup(lambda: stream.released)
    elif exit_path == "abandon":
        h.control.results[BackendOperation.status].append(Ok(value=exact_status()))
        seen = []

        def cancel_ready_waiter(event):
            if event.kind is TransportEventKind.ready:
                seen.append(event.stream)
                pending.cancel()

        subscription = h.transport.subscribe(cancel_ready_waiter)
        pending = asyncio.create_task(h.start(receiver=h.a, ctx=ctx, mirror_video_policy=policy))
        with pytest.raises(asyncio.CancelledError):
            await pending
        await until_cleanup(lambda: bool(h.control.calls(BackendOperation.disconnect)))
        subscription.close()
        assert len(seen) == 1
        handle = seen[0]
        await until_cleanup(lambda: handle in h.transport._released)
        assert h.events[-1].kind is TransportEventKind.stopped
        stream = None
    else:
        if exit_path == "source-refusal":
            row = replace(exact_status().streams[0], source=BackendSource(
                type=1, width=1920, height=1080, x=0, y=0, has_position=True,
            ))
            sample = replace(exact_status(), streams=(row,))
        elif exit_path == "readiness-timeout":
            sample = resolution_status(h.a, "streaming", str(ctx.operation_id))
        else:
            assert exit_path == "resolution-refusal"
            sample = StatusReply(
                state="idle", device=None, target=None, has_audio=False, audio_muted=False,
                needs_credential=False, credential_kind=None, streams=(),
                resolution_failures=(ResolutionFailure(
                    target=h.a.canonical_host, attempt_id=str(ctx.operation_id),
                    code="resolution_unsupported",
                ),),
            )
            h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
                target=h.a.canonical_host, attempt_id=str(ctx.operation_id),
                outcome="failure_acknowledged",
            )))
        pending, gate = await hold_capped_start(h, h.a, ctx)
        stream = h.transport._streams[ctx.transport_lease_id]
        handle = stream.handle
        assert handle is not None
        if exit_path == "readiness-timeout":
            h.control.results[BackendOperation.status].extend(Ok(value=sample) for _ in range(99))
        gate.release(Ok(value=sample))
        if exit_path == "readiness-timeout":
            await until_cleanup(lambda: stream.verification_deadline is not None)
            deadline = stream.verification_deadline
            assert deadline == h.clock.now() + SOURCE_TIMEOUT
            assert not pending.done() and h.control.calls(BackendOperation.disconnect) == []
            h.scheduler.advance(deadline - h.clock.now())
        result = await pending
        assert_error(result, ErrorCode.unsupported_source if exit_path == "source-refusal"
                     else ErrorCode.unsupported_mode)
        if verifier is not None:
            assert verifier.calls == [(h.source.connector, sample.streams[0].source)]

    await until_cleanup(lambda: handle in h.transport._released)
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == expected_calls
    assert all(call["target"]["canonical_host"] == h.a.canonical_host for call in calls)
    assert all(call["payload"]["attempt_id"] == str(handle.start_operation_id) for call in calls)
    assert all(call["payload"]["resolution_failure_ack"] is True for call in calls)
    if exit_path in {"stop", "retry-cleanup"}:
        assert all(call["context"]["operation_id"] != handle.start_operation_id for call in calls)
    else:
        assert all(call["context"]["operation_id"] == handle.start_operation_id for call in calls)
    assert handle.lease_id not in h.transport._streams and handle not in h.transport._retired
    assert h.control.active_attempts.get(h.a.canonical_host) is None
    assert h.a.receiver_id not in h.control.connected
    assert sum(event.kind is TransportEventKind.ready for event in h.events) == int(expect_ready)
    assert sum(event.kind is TransportEventKind.stopped for event in h.events) == 1
    if stream is not None:
        assert stream.released
```

The internal failure cases retain their provisional handle while the first status is held, then release that exact scripted observation. Keep this gate before any source or failure processing. The readiness-timeout case has 99 additional missing-size samples queued before fake time advances.

Add the dedicated single-case regression `test_capped_cleanup_uses_original_start_id_not_stop_id` as the Task 14 anchor.


Add this dedicated Task 14 anchor before the lost-reply case.

```python
@pytest.mark.asyncio
async def test_capped_cleanup_uses_original_start_id_not_stop_id(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    handle = await start_capped(h, h.a, ctx)
    result = await h.transport.stop_stream(handle, stop_context_for(handle))
    call = h.control.calls(BackendOperation.disconnect)[-1]
    assert call["payload"]["attempt_id"] == str(handle.start_operation_id)
    assert call["payload"]["resolution_failure_ack"] is True
    assert call["context"]["operation_id"] != handle.start_operation_id
    assert isinstance(result, Ok)
```

Keep the payload assertions before the result assertion in this selected mutation test. Its default receipt deliberately echoes the dispatched payload ID. Under the `original_attempt_id` mutant the transport may reject that receipt, but the first failing assertion is the recorded original-attempt payload assertion required by `EXPECTED_FAILURES`. Preserve separate exact-reply validation with `test_attempt_disconnect_requires_exact_completion_envelope` at the backend boundary and `test_capped_cleanup_rejects_wrong_attempt_receipt` below at the transport boundary.

```python
@pytest.mark.asyncio
async def test_capped_cleanup_rejects_wrong_attempt_receipt(tmp_path):
    h = resolution_harness(tmp_path)
    handle = await start_capped(h, h.a, context())
    h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id="wrong-valid-attempt", outcome="active_stopped",
    )))
    result = await h.transport.stop_stream(handle, stop_context_for(handle))
    call = h.control.calls(BackendOperation.disconnect)[-1]
    assert call["payload"]["attempt_id"] == str(handle.start_operation_id)
    assert_error(result, ErrorCode.cleanup_timeout)
    assert h.transport._streams[handle.lease_id].handle == handle
    assert handle not in h.transport._released
    assert h.control.active_attempts[h.a.canonical_host] == str(handle.start_operation_id)
```

Add this lost-reply case using a real handle and the public `stop_stream` API. The first complete command result is uncertain. The repeated exact response identifies A as already retired while the backend may have B active at the same target.

```python
@pytest.mark.asyncio
async def test_capped_ack_retry_after_lost_reply_preserves_newer_attempt(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    handle = await start_capped(h, h.a, ctx)
    attempt_id = str(handle.start_operation_id)
    h.control.results[BackendOperation.disconnect].append(
        Err(error=diagnostic(ErrorCode.transport_failed)),
    )
    first = await h.transport.stop_stream(handle, stop_context_for(handle))
    assert isinstance(first, Err) and first.error.code is ErrorCode.cleanup_timeout
    h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id=attempt_id, outcome="already_retired",
    )))
    second = await h.transport.stop_stream(handle, stop_context_for(handle))
    assert isinstance(second, Ok)
    calls = h.control.calls(BackendOperation.disconnect)
    assert [call["payload"]["attempt_id"] for call in calls] == [attempt_id, attempt_id]
    assert all(call["payload"]["resolution_failure_ack"] is True for call in calls)
    assert all(call["context"]["operation_id"] != handle.start_operation_id for call in calls)
```

Retain Task 8's `Control.active_attempts` map and default exact connect/disconnect behavior. Add this method to `Control` for scripted status and disconnect results. Call it immediately before returning a non-`None` gate result and immediately before returning a queued result, after the existing `BaseException` branch. Both branches call `self.apply_scripted_resolution_effect(operation, receiver, payload, result)` exactly once. Ordinary replies retain their current behavior.

```python
def apply_scripted_resolution_effect(self, operation, receiver, payload, result):
    if not isinstance(result, Ok):
        return
    if operation is BackendOperation.status and isinstance(result.value, StatusReply):
        for failure in result.value.resolution_failures:
            if self.active_attempts.get(failure.target) != failure.attempt_id:
                continue
            del self.active_attempts[failure.target]
            for receiver_id in tuple(self.connected):
                if self.targets.get(receiver_id) == failure.target:
                    self.connected.discard(receiver_id)
                    self.audio.discard(receiver_id)
        return
    if operation is not BackendOperation.disconnect or not isinstance(result.value, DisconnectReply):
        return
    receipt = result.value
    if (receiver is None or receipt.target != receiver.canonical_host
            or receipt.attempt_id != getattr(payload, "attempt_id", None)
            or receipt.outcome not in {"active_stopped", "failure_acknowledged", "already_retired"}):
        return
    if self.active_attempts.get(receipt.target) == receipt.attempt_id:
        del self.active_attempts[receipt.target]
        self.connected.discard(receiver.receiver_id)
        self.audio.discard(receiver.receiver_id)
```

A scripted exact failure status represents the producer's already-completed detach. A successful exact receipt represents completed release. Neither can mutate a different attempt. In the lost-reply case, after A's uncertain response, set the map's target value to B and verify the scripted A `already_retired` receipt leaves B unchanged. This map is test instrumentation at the existing Control seam.

```python
@pytest.mark.asyncio
async def test_capped_cleanup_accepts_exact_receipt_with_newer_target_row(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    handle = await start_capped(h, h.a, ctx)
    attempt_id = str(handle.start_operation_id)
    status_reads = len(h.control.calls(BackendOperation.status))
    h.control.active_attempts[h.a.canonical_host] = "newer-attempt-B"
    h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id=attempt_id, outcome="already_retired",
    )))
    result = await h.transport.stop_stream(handle, stop_context_for(handle))
    assert isinstance(result, Ok)
    assert len(h.control.calls(BackendOperation.status)) == status_reads
    assert h.control.active_attempts[h.a.canonical_host] == "newer-attempt-B"
    call = h.control.calls(BackendOperation.disconnect)[-1]
    assert call["payload"]["attempt_id"] == attempt_id
    assert call["payload"]["resolution_failure_ack"] is True
```

Add `test_capped_cleanup_uncertainty_retains_exact_retry_obligation`, `test_unknown_attempt_cannot_borrow_retirement_evidence`, and `test_resolution_attempt_does_not_relax_address_or_daemon_cleanup_fences`. For every capped case, construct `h = resolution_harness(tmp_path)` so `h.features` and `h.control.profile_features` both advertise the recognized third table.

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/transport/test_doubletake.py tests/session/test_stop_matrix.py tests/session/test_shutdown.py -k 'capped or attempt or cleanup' -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t9-red-XXXXXX)"`

Expected result: the exact capped cleanup branch from Task 8 exists, while the new concurrent completion, lost-reply, newer-attempt, unknown-ID, and retry-retention assertions fail until this task completes them.

### Step 2: Make capped cleanup exact and idempotent

Branch only when the retained stream has a cap.

```python
if stream.attempt_id is not None:
    payload = DisconnectPayload(
        attempt_id=stream.attempt_id,
        resolution_failure_ack=True,
    )
    result = await self._request(
        stream.daemon, BackendOperation.disconnect, stream.target,
        payload, context, cleanup=True,
    )
    if isinstance(result, Err):
        return _failure(ErrorCode.cleanup_timeout)
    if not isinstance(result.value, DisconnectReply):
        return _failure(ErrorCode.cleanup_timeout)
    if result.value.target != stream.target.canonical_host or result.value.attempt_id != stream.attempt_id:
        return _failure(ErrorCode.cleanup_timeout)
    if result.value.outcome not in {
        "active_stopped", "failure_acknowledged", "already_retired",
    }:
        return _failure(ErrorCode.cleanup_timeout)
else:
    result = await self._request(
        stream.daemon, BackendOperation.disconnect, stream.target,
        EmptyPayload(), context, cleanup=True,
    )
```

For capped cleanup, retain `_streams`, retired handles, failure obligations, and actor handoff until the exact response and final authority check succeed. Do not require the target to have no row. Retry with the same `stream.attempt_id`, even when the current command context has a different operation ID. Keep auto cleanup byte-compatible.

For capped cleanup, derive `original_attempt_id = str(stream.handle.start_operation_id)` and assert it equals the retained `stream.attempt_id` before building `DisconnectPayload`. Pass the caller's fresh context only for an explicit later `Stop` or `RetryCleanup` command. Internal `_abandon_completed` and the `_start` failure tail pass `stream.context`, preserving the original Start context for abandonment, source refusal, local readiness timeout, asynchronous resolution refusal, endpoint retirement, and daemon recovery. The payload attempt and the context operation are separate assertions. A later command may have a distinct operation context, but it never replaces the payload's original attempt ID.

### Step 3: Verify uncertainty and concurrent target isolation

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/transport/test_doubletake.py tests/session/test_stop_matrix.py tests/session/test_shutdown.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t9-green-XXXXXX)"
```

Confirm `already_retired` settles a lost reply, `attempt_mismatch` does not mutate a newer attempt, cleanup timeout blocks new acquisition, and address or daemon replacement fences remain authoritative.

### Step 4: Commit

```bash
git add src/airplay_linux/transport/doubletake.py tests/transport/test_doubletake.py tests/session/test_stop_matrix.py tests/session/test_shutdown.py
git commit -m "feat(transport): make capped cleanup attempt-aware and idempotent"
```

## Task 10: Join credential reporting to verified readiness and session retry authority

**Implementer tier:** Capable

**Lane/category:** Session actor / credential lifecycle / reconnect policy

**Dependencies:** Task 4, Task 8, and Task 9

**Files:**

- Modify: `src/airplay_linux/domain/messages.py:420-424`
- Modify: `src/airplay_linux/session/engine.py:175-260,324-336,754-824`
- Modify: `src/airplay_linux/session/mirror.py:114-455,510-1120`
- Modify: `src/airplay_linux/session/reconnect.py:313-596`
- Modify: `src/airplay_linux/session/virtual.py:690-735`
- Modify: `src/airplay_linux/session/cleanup.py:200-380,490-977`
- Test: `tests/session/test_reconnect.py`
- Test: `tests/session/test_mirror_and_trust.py`
- Test: `tests/session/test_lifecycle_regressions.py`
- Test: `tests/session/test_pairing_integration.py`
- Test: `tests/integration/test_lifecycle_matrix.py`

**Interfaces:**

- Consumes: finalized `StreamHandle.video_size`, exact transport ready and failure events, `RelayStartOptions` policy and attempt fields, and existing credential marker ownership.
- Produces: `SessionContext._mirror_ready_by_lease: dict[LeaseId, StreamHandle]` scoped to the actor generation.
- Produces: `_CredentialRun.streaming_observed_at`, `verified_ready`, and `resolution_refused` transient fields.
- Produces: `_maybe_report_credential_connected(ctx: SessionContext, submission_id: OperationId) -> None` with no I/O.
- Produces: `TimerEvent.kind == "credential_report_deadline"`, scheduled from the original reply deadline and handled by the Mirror actor without changing reconnect timer ownership.
- Produces: Mirror snapshots that clear `mirror_video_size` on a new start, stop, loss, replacement, recovery, or failed lease, and copy the current handle’s `video_size` on success.
- Produces: terminal `unsupported_mode` behavior with no automatic retry and cleanup-timeout precedence when exact release is uncertain.
- Produces: Virtual success and reconfiguration that never write Mirror telemetry.

### Step 1: Add red actor and credential-ordering tests

Import `BackendFeatures`, `BackendStream`, `DisconnectReply`, and `StatusReply` from `airplay_linux.backend.contract`, `BackendOperation` from `airplay_linux.backend.control`, `SOURCE_POLL_INTERVAL` from `airplay_linux.transport.doubletake`, and `MirrorVideoPolicy` and `Size` from `airplay_linux.domain.resources` into `tests/session/test_lifecycle_regressions.py`.

Use the existing `real_credential_rig(tmp_path)` helper and `CredentialControl` in `tests/session/test_lifecycle_regressions.py`. That helper constructs a real `DoubleTakeTransport`, real `SessionManager` Mirror handlers, real credential recovery coordinator and marker store, a pending Start, and a typed backend control seam. Add `DisconnectReply` from `airplay_linux.backend.contract`, plus `MirrorVideoPolicy` and `Size` from `airplay_linux.domain.resources`. Extend `real_credential_rig` to `async def real_credential_rig(tmp_path, *, policy: MirrorVideoPolicy = MirrorVideoPolicy())` and install it by replacing `rig.deps.mirror_video_policy` before building `SessionManager`. Extend `CredentialControl` with one current typed `StatusReply` and `set_status(status: StatusReply)`. Each `BackendOperation.status` request returns that exact current value until the test changes it, so transport readiness and credential observation can see the same sample. Count reads for observation assertions. Add `advance_credential_observation(rig)` that calls `rig.scheduler.advance(SOURCE_POLL_INTERVAL)` and then `await settle_resources(rig)`. Call it after replacing a sample while the readiness owner is waiting. The exact feature construction in `real_credential_rig` is `replace(ApplicationContractProfile(socket_path=registry.record.socket_path).features, credential_relay=True, target_volume=True, target_resolution=True)`. Compute it before constructing `CredentialControl` and pass the same object to `DoubleTakeTransport`.


```python
class CredentialControl:
    def __init__(self, registry, clock, *, profile_features: BackendFeatures):
        self.registry, self.clock = registry, clock
        self.profile_features = profile_features
        self.state = "pin_required"
        self.reply = Deferred()
        self.submission_context = None
        self.disconnects = []
        self.other = target("other", address="192.0.2.99")
        self.no_spawn = False
        self.current_status: StatusReply | None = None
        self.status_reads = 0
        self.attempt_id = None
        self.destination = target()

    def set_status(self, status: StatusReply) -> None:
        assert type(status) is StatusReply
        self.current_status = status

    async def handshake(self, owner_token, instance_uuid):
        from airplay_linux.backend.control import Handshake
        return Ok(value=Handshake(
            instance_uuid=instance_uuid, owner_token=owner_token,
            daemon=self.registry.record.daemon, protocol_version="v1",
        ))

    async def request(self, operation, destination, payload, operation_context, *, dispatch_fence=None):
        from airplay_linux.backend.contract import AckReply
        if dispatch_fence is not None:
            checked = dispatch_fence()
            if isinstance(checked, Err):
                return checked
        if operation is BackendOperation.connect:
            if payload.max_resolution is not None and not self.profile_features.target_resolution:
                return Err(error=diagnostic(ErrorCode.unsupported_operation))
            self.destination = destination
            self.attempt_id = payload.attempt_id
            return Ok(value=AckReply(
                operation="connect", target=destination.canonical_host, state="pin_required",
            ))
        if operation is BackendOperation.disconnect:
            self.disconnects.append(destination.canonical_host)
            self.state, self.current_status = None, None
            if getattr(payload, "attempt_id", None) is not None:
                return Ok(value=DisconnectReply(
                    target=destination.canonical_host, attempt_id=payload.attempt_id,
                    outcome="active_stopped",
                ))
            return Ok(value=AckReply(operation="disconnect", target=destination.canonical_host))
        assert operation is BackendOperation.status
        self.status_reads += 1
        if self.current_status is not None:
            return Ok(value=self.current_status)
        other = BackendStream(
            device="Other receiver", target=self.other.canonical_host, state="pin_required",
            credential_kind="pin", has_audio=False, audio_muted=False,
        )
        rows = (other,)
        if self.state is not None:
            rows += (BackendStream(
                device="Receiver", target=self.destination.canonical_host, state=self.state,
                credential_kind="pin" if self.state == "pin_required" else None,
                has_audio=False, audio_muted=False, attempt_id=self.attempt_id,
            ),)
        return Ok(value=StatusReply(
            state="pin_required", device=other.device, target=other.target,
            has_audio=False, audio_muted=False, needs_credential=True,
            credential_kind="pin", streams=rows,
        ))

    async def submit_credential(self, destination, payload, operation, *, dispatch_fence):
        from airplay_linux.backend.contract import CredentialDispatchFailure, CredentialSubmissionReply
        assert isinstance(dispatch_fence(), Ok)
        self.submission_context = operation
        await self.reply.wait()
        if self.no_spawn:
            return CredentialDispatchFailure(
                dispatch_state="no_spawn", refusal="stale",
                error=diagnostic(ErrorCode.stale_event),
            )
        self.state = "connecting"
        return CredentialSubmissionReply(reply_at=self.clock.now(), accepted=True)

    async def close(self):
        return None
```

The real helper constructs it with the same `features` passed to `DoubleTakeTransport`. Use this scheduler barrier at an observation that has already entered the existing readiness wait.

```python
async def advance_credential_observation(rig):
    rig.scheduler.advance(SOURCE_POLL_INTERVAL)
    await settle_resources(rig)
```



Drive the pending prompt through the existing message API. The raw streaming row is observed by the real transport and actor. The acquisition remains pending until the original readiness owner receives the valid exact-attempt row and emits the ready event.

```python
def status_for_streaming(destination, *, attempt_id, video_width, video_height):
    video_size = None
    if video_width is not None and video_height is not None:
        video_size = Size(width=video_width, height=video_height)
    row = BackendStream(
        device="Receiver", target=destination.canonical_host, state="streaming",
        has_audio=False, audio_muted=False, attempt_id=attempt_id,
        video_size=video_size,
    )
    return StatusReply(
        state="streaming", device="Receiver", target=destination.canonical_host,
        has_audio=False, audio_muted=False, needs_credential=False,
        credential_kind=None, streams=(row,),
    )
```

```python
@pytest.mark.asyncio
async def test_capped_credential_connected_waits_for_verified_ready(tmp_path):
    h = await real_credential_rig(
        tmp_path,
        policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    state = h.rig.manager.snapshot(h.destination.receiver_id)
    prompt = state.credential_prompt
    assert prompt is not None and state.stream is None
    attempt_id = str(state.operation_id)
    h.control.set_status(status_for_streaming(
        h.destination, attempt_id=attempt_id, video_width=None, video_height=None,
    ))
    submit = asyncio.create_task(h.rig.manager.dispatch(SubmitCredential(
        receiver_id=h.destination.receiver_id,
        challenge_id=prompt.challenge.challenge_id,
        value=SensitiveText("credential-ready-canary"),
    )))
    h.control.reply.resolve(Ok(value=None))
    await settle_resources(h.rig)
    pending = h.rig.manager.snapshot(h.destination.receiver_id)
    assert pending.credential_prompt.report is None
    assert pending.stream is None
    assert h.coordinator.markers[0].state == "retired"
    h.control.set_status(status_for_streaming(
        h.destination, attempt_id=attempt_id, video_width=1280, video_height=720,
    ))
    await advance_credential_observation(h.rig)
    state = h.rig.manager.snapshot(h.destination.receiver_id)
    assert state.credential_prompt.report == "connected"
    assert state.stream.video_size == Size(width=1280, height=720)
    assert state.mirror_video_size == Size(width=1280, height=720)
    assert (await submit).accepted
```

Add `test_capped_resolution_refusal_suppresses_queued_credential_success` using the same rig and an exact matching `resolution_failures` status row, then queue the existing marker completion after the refusal. Assert `unsupported_mode`, no Connected report, no automatic retry, and exact acknowledgement cleanup.

Add `test_capped_credential_report_expires_at_original_deadline` in `tests/session/test_lifecycle_regressions.py`. Hold the ready event until after `run.reply.reply_at + CONNECT_STREAMING_TIMEOUT`, advance the existing scheduler to that exact deadline, assert `not_observed_streaming` and cleared join evidence, then deliver a late matching ready event and assert the report remains non-connected.

Add the named tests `test_resolution_refusal_is_terminal_for_current_intent`, `test_resolution_cleanup_timeout_blocks_until_exact_retry`, `test_mirror_video_size_tracks_only_current_successful_lease`, `test_capped_credential_ready_and_marker_settlement_commute`, `test_capped_credential_cleanup_keeps_marker_authority_independent`, and `test_mirror_policy_survives_composed_lifecycle_continuations`. Add four owner-race cases using `real_credential_rig` and a pending original Start. `test_capped_credential_ready_rejects_wrong_target_owner`, `test_capped_credential_ready_rejects_daemon_replacement`, `test_capped_credential_ready_rejects_endpoint_generation_change`, and `test_capped_credential_ready_rejects_trust_generation_change` must each admit a row or ready event with exactly one corrupted owner component and assert no visible Connected report and no stale handle publication.

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/session/test_reconnect.py tests/session/test_mirror_and_trust.py tests/session/test_lifecycle_regressions.py tests/session/test_pairing_integration.py tests/integration/test_lifecycle_matrix.py -k 'capped or mirror_video or resolution_refusal or cleanup_timeout' -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t10-red-XXXXXX)"`

Expected result: FAIL because credential reporting currently treats raw streaming as connected and session snapshots have no Mirror telemetry handling.

### Step 2: Add the readiness join and transient session projection

In the raw-status branch, pin the sequence `run.streaming_observed_at = self.deps.clock.now()` followed by `self._maybe_report_credential_connected(ctx, submission_id)`. The helper remains the only branch allowed to render `connected` for a capped run.

```python
def _maybe_report_credential_connected(
    self, ctx: SessionContext, submission_id: OperationId,
) -> None:
    run = _credential_runs(ctx).get(submission_id)
    settlement = ctx.credential_settlements.get(submission_id)
    prompt = ctx.state.credential_prompt
    if run is None or settlement is None or prompt is None:
        return
    if run.reply is None or run.streaming_observed_at is None or not run.retired:
        return
    deadline = run.reply.reply_at + CONNECT_STREAMING_TIMEOUT
    if run.streaming_observed_at >= deadline or self.deps.clock.now() >= deadline:
        return
    if run.resolution_refused or run.report_expired or settlement.report_suppressed:
        return
    ready = ctx._mirror_ready_by_lease.get(settlement.owner.owner_lease)
    if ready is None:
        return
    owner = settlement.owner
    if (
        ctx.state.receiver_id != owner.receiver_id
        or ctx.state.target != owner.target
        or ctx.state.target is None
        or ctx.state.target.endpoint_fingerprint != owner.endpoint_fingerprint
        or ctx.state.target.endpoint_generation != owner.endpoint_generation
        or ctx.state.operation_id != owner.start_operation_id
        or ctx.state.session_generation != owner.session_generation
        or ctx.state.trust_generation != owner.trust_generation
        or ctx.state.transport_lease_id != owner.owner_lease
        or ready.receiver_id != owner.receiver_id
        or ready.endpoint_fingerprint != owner.endpoint_fingerprint
        or ready.endpoint_generation != owner.endpoint_generation
        or ready.start_operation_id != owner.start_operation_id
        or ready.daemon_instance_uuid != owner.daemon_instance_uuid
        or ready.lease_id != owner.owner_lease
        or ctx.state.stream != ready
    ):
        return
    self._credential_report(ctx, settlement, report="connected")
    run.verified_ready = ready
```

Admit ready-map entries only from a current Mirror event whose receiver, exact target, original Start ID, endpoint fingerprint/generation, session/trust generations, daemon instance, and lease match the active owner. Remove entries on lease retirement, Stop, Cancel, supersession, target/daemon replacement, or actor-generation change. Never retain ready evidence across a new actor generation.

Make these four call sites explicit in the actor implementation.

1. In `MirrorLifecycle._credential_effect`, after an exact raw streaming row sets `run.streaming_observed_at`, call `_maybe_report_credential_connected(ctx, submission_id)` before invoking the existing terminal marker transition.
2. In its `credential_transition`, `credential_retire`, and `credential_generation` completion branches, call the helper after `run.retired` and transport marker generation have been updated. Replace the existing `TerminalReplyRetirement` direct `report="connected"` branch for capped runs with this helper call. Preserve the old auto branch.
3. In standalone Mirror ready-event admission and the inherited `VirtualLifecycle._effect` `backend_event` branch at `session/virtual.py:705-734`, preserve the existing owner checks. For a current Mirror ready event only, store the finalized handle in `ctx._mirror_ready_by_lease` before assigning `runtime.pending_ready`, then iterate the current owner's credential settlement IDs through the helper. Do not write the map from a Virtual event. Preserve the pending-ready bridge until acquisition adoption.
4. In both standalone and composed `transport_start` effect-success branches, call the helper after `ctx.apply(stream=handle, ...)` and pending-ready replay, using the exact adopted handle. Ready-before-result and result-before-ready therefore converge without another status poll.


Add `"credential_report_deadline"` to the `TimerEvent.kind` Literal in `src/airplay_linux/domain/messages.py:420-424`. `SessionContext.schedule(kind: str, when: float, context: OperationContext)` in `src/airplay_linux/session/engine.py:324-336` remains a string-dispatch boundary. If its internal cast enumerates timer values, extend that cast for the new value without changing the schedule annotation or moving timer ownership. In `MirrorLifecycle.reconnect`, route only that kind to a new deadline handler. The handler checks the actor's current `OperationContext` and pending submission owner before settling, so an old deadline cannot affect a replacement run. The timer fires at the original `run.reply.reply_at + CONNECT_STREAMING_TIMEOUT`. At expiry, actor event ordering first processes already-admitted ready and marker completions. If the join is incomplete, clear retained raw/ready evidence and settle `not_observed_streaming` for a complete reply or `outcome_unknown` for an uncertain reply. A later ready event cannot authorize a report after the original deadline. Cancel the timer on settlement. It schedules no polling.



Store the report expiry handle on `_CredentialRun.report_timer: object | None`, with `report_expired: bool = False`. Arm it when a complete `Submitted` reply is recorded, using the original reply timestamp. Use `self.deps.scheduler.call_at(deadline, fire)`, where `fire` only enqueues a `TimerEvent` with kind `credential_report_deadline` and the captured current Start `OperationContext`. Keep this handle outside `SessionContext._timers`, since readiness calls `ctx.cancel_timers()` for reconnect bookkeeping before marker retirement may finish. The Mirror deadline handler checks the current Start owner and iterates only that owner's pending capped runs whose original deadlines elapsed. It marks them expired once, clears retained join evidence, cancels the per-run timer, and projects the fixed terminal report. Stop, cancellation, supersession, refusal, or successful joined reporting also cancel the per-run handle. `_maybe_report_credential_connected` rejects `run.report_expired` and every invocation at or after the original deadline. No additional polling task is created.

 A capped credential observation filters rows and failures by exact target and the snapshotted `RelayStartOptions.attempt_id`. Only the exact target-and-attempt streaming row can set `streaming_observed_at`. The observer may settle marker evidence on a row with missing or malformed size, but it cannot verify size, acknowledge a failure, or set `connected`. Set `resolution_refused=True` and clear any queued success evidence before processing late marker or report completions for the same owner.

On Mirror success, copy `handle.video_size` into `mirror_video_size`, including `None` for auto. Clear it on new lease, stop, loss, endpoint retirement, recovery start, and failed cleanup. Treat `unsupported_mode` as terminal with `next_retry_at=None` and preserve explicit Retry availability only after exact cleanup settles. Treat `cleanup_timeout` as a cleanup barrier that blocks acquisition. Keep the unchanged Virtual fields and retry/recreation paths.

### Step 3: Verify event permutations and retry authority

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/session/test_reconnect.py tests/session/test_mirror_and_trust.py tests/session/test_lifecycle_regressions.py tests/session/test_pairing_integration.py tests/integration/test_lifecycle_matrix.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t10-green-XXXXXX)"
```

Confirm status-before-ready, ready-before-status, marker-before-ready, acquisition-effect-before-ready, and cancellation or endpoint replacement all produce at most one current report. Confirm a later refusal suppresses a queued success and never reopens the prompt or starts an automatic retry.

### Step 4: Commit

```bash
git add src/airplay_linux/domain/messages.py src/airplay_linux/session/engine.py src/airplay_linux/session/mirror.py src/airplay_linux/session/reconnect.py src/airplay_linux/session/virtual.py src/airplay_linux/session/cleanup.py tests/session/test_reconnect.py tests/session/test_mirror_and_trust.py tests/session/test_lifecycle_regressions.py tests/session/test_pairing_integration.py tests/integration/test_lifecycle_matrix.py
git commit -m "feat(session): join credential reports to verified mirror readiness"
```

## Task 11: Preserve durable session bytes and exclude transient Mirror evidence

**Implementer tier:** Standard

**Lane/category:** Storage compatibility / persistence boundary

**Dependencies:** Task 10

**Files:**

- Modify: `src/airplay_linux/session/persistence.py:20-34`
- Modify: `src/airplay_linux/storage/codecs.py:569-620,822-870`
- Test: `tests/storage/test_atomic_records.py`
- Test: `tests/storage/test_repositories.py`
- Test: `tests/storage/test_secret_boundaries.py`

**Interfaces:**

- Consumes: `SessionSnapshot.mirror_video_size` and `StreamHandle.video_size` from Task 1, plus the existing schema and codec allowlists.
- Produces: `_safe_snapshot` explicitly clearing `mirror_video_size` before a custom store sees a snapshot.
- Produces: `_STREAM_FIELDS` and `_SESSION_FIELDS` unchanged in durable field inventory. Keep the final `_SESSION_FIELDS` entry `("cleanup_pending", _plain(_flag)),` and do not add `mirror_video_size` or `video_size` to either durable allowlist.
- Produces: `_load_stream` returning `video_size=None` for legacy and current stream documents.
- Produces: `encode_session(snapshot_with_telemetry) == encode_session(snapshot_without_telemetry)` and startup recovery snapshots with `mirror_video_size=None`.

In `tests/storage/test_repositories.py`, import `SessionSnapshot` from `airplay_linux.domain.records`. Use the already imported `rich_snapshot()` and `codecs` module for the prior version-1 documents. Do not add a `prior_session_fixtures()` helper.

```python
def test_mirror_telemetry_does_not_change_session_wire_bytes():
    base = rich_snapshot()
    with_size = replace(base, mirror_video_size=Size(width=1280, height=720))
    assert encode_session(with_size) == encode_session(base)
    assert b"mirror_video_size" not in encode_session(with_size)
    assert b"video_size" not in encode_session(with_size)


def test_prior_session_documents_load_without_mirror_evidence():
    current = codecs.encode_session(rich_snapshot())
    legacy_without_connector = json.loads(current)
    legacy_without_connector["stream"].pop("source_connector")
    payloads = (
        codecs.encode_session(SessionSnapshot.idle(target().receiver_id)),
        current,
        json.dumps(legacy_without_connector).encode(),
    )
    for payload in payloads:
        state = codecs.decode_session(payload)
        assert state.mirror_video_size is None
        if state.stream is not None:
            assert state.stream.video_size is None
```

Add `test_safe_snapshot_excludes_mirror_policy_and_size_for_custom_store` in `tests/storage/test_secret_boundaries.py`. Define this local recording store in the test.

```python
class RecordingSessionStore:
    def __init__(self):
        self.states = []

    async def save(self, state):
        self.states.append(state)
        return Ok(value=None)
```

Construct the existing `SessionRig`, wrap its real manager and this recording store in `SessionPersistence`, and call `record` with this concrete value.

```python
rig = SessionRig()
store = RecordingSessionStore()
persistence = SessionPersistence(rig.manager, store)
destination = target()
handle = StreamHandle(
    receiver_id=destination.receiver_id,
    endpoint_generation=destination.endpoint_generation,
    endpoint_fingerprint=destination.endpoint_fingerprint,
    backend_stream_id="transient-stream",
    daemon_instance_uuid=InstanceId(UUID(int=81)),
    lease_id=LeaseId(UUID(int=82)),
    start_operation_id=OperationId(UUID(int=83)),
    video_size=Size(width=1280, height=720),
)
state = replace(
    source_snapshot(), target=destination,
    mirror_video_size=Size(width=1280, height=720), stream=handle,
)
persistence.record(state)
assert isinstance(await persistence.flush(), Ok)
assert store.states[0].mirror_video_size is None
assert store.states[0].stream is None
```

Also assert the in-memory ownership split directly: `SessionSnapshot` declares `mirror_video_size` but no `mirror_video_policy`; `SavedReceiver` and `StartRequest` declare neither `mirror_video_size` nor `mirror_video_policy`. Assert `_SESSION_FIELDS` omits `mirror_video_size`, `_STREAM_FIELDS` omits `video_size`, and credential-marker/export allowlists omit both policy and telemetry names. The in-memory field must exist while the durable field remains absent.

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; "$PYTHON" -m pytest -q tests/storage/test_atomic_records.py tests/storage/test_repositories.py tests/storage/test_secret_boundaries.py -k 'mirror or session or stream' -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t11-red-XXXXXX)"`

### Step 2: Implement the persistence exclusion

Keep the existing fields in `_safe_snapshot` and add only the new transient field to that `replace` call.

```python
def _safe_snapshot(state: SessionSnapshot) -> SessionSnapshot:
    clean = replace(
        state,
        mirror_video_size=None,
        challenge=None,
        credential_prompt=None,
        stream=None,
        transport_lease_id=None,
        audio_operation_id=None,
        audio=AudioState.Disabled,
        muted=False,
        next_retry_at=None,
        remembered_volume=None,
        effective_volume=None,
        last_audible_volume=None,
        volume_state=None,
        audio_close_pending=False,
        volume_save_failed=False,
        trust=TrustState.CleanupRequired if state.trust is TrustState.Pairing else state.trust,
    )
    return decode_session(encode_session(clean))
```

Do not add the launch policy or encoded size to receiver preferences, recovery markers, diagnostic exports, or durable session fields. `_load_stream` must accept both existing nested stream shapes and construct `StreamHandle(video_size=None)`.

### Step 3: Verify exact bytes and recovery

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/storage/test_atomic_records.py tests/storage/test_repositories.py tests/storage/test_secret_boundaries.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t11-green-XXXXXX)"
```

Confirm schema `airplay-linux/session`, version 1, and `_SESSION_FIELDS` remain unchanged. Confirm Virtual remembered resolution, observed resolution, queued starts, and receiver preferences retain their prior bytes and meanings.

### Step 4: Commit

```bash
git add src/airplay_linux/session/persistence.py src/airplay_linux/storage/codecs.py tests/storage/test_atomic_records.py tests/storage/test_repositories.py tests/storage/test_secret_boundaries.py
git commit -m "fix(storage): keep mirror encoded size transient"
```

## Task 12: Add the read-only Mirror encoded-size UI projection

**Implementer tier:** Advanced

**Lane/category:** UI projection / Qt rendering

**Dependencies:** Task 10 and Task 11

**Files:**

- Modify: `src/airplay_linux/ui/state.py:171-210,410-480`
- Modify: `src/airplay_linux/ui/presenter.py:592-645,700-740`
- Modify: `src/airplay_linux/ui/window.py:331-490,548-563,778-825`
- Test: `tests/ui/test_state_projection.py`
- Test: `tests/ui/test_presenter.py`
- Test: `tests/ui/test_dashboard_widgets.py`

**Interfaces:**

- Consumes: `SessionSnapshot.mirror_video_size`, `Mode`, and existing `_format_size` and projection authority.
- Produces: `PaneState.mirror_video_size: Size | None = None` and `PaneState.mirror_video_size_readout: str = "Unknown"`.
- Produces: a read-only `QLabel` with object name `mirrorVideoSizeLabel`, accessible name `Encoded Mirror size`, and a separate static label `Encoded Mirror size`.
- Produces: Mirror-only display in Connecting, active, failed, and cleanup states, with `Unknown` when absent and hidden in Virtual mode.
- Produces: no command, preference write, resolution candidate, `ResolutionDecision`, Virtual mismatch, or recreation action from telemetry.

### Step 1: Add red projection and widget tests

Use the test-local helpers already defined in `tests/ui/test_state_projection.py` (`_mirroring_state()` and `inputs()`) and `tests/ui/test_presenter.py` (`PresenterRig`, `virtual_snapshot`). Do not add `mirror_snapshot`, `mirror_inputs`, `virtual_inputs`, `virtual_snapshot()` without its required rig, or a `presenter` fixture.

```python
def test_encoded_mirror_size_is_read_only_and_mode_scoped():
    mirror = replace(
        _mirroring_state(), mirror_video_size=Size(width=1280, height=720),
    )
    pane = project(mirror, inputs())
    assert pane.mirror_video_size == Size(width=1280, height=720)
    assert pane.mirror_video_size_readout == "1280 × 720"
    virtual = replace(mirror, mode=Mode.VIRTUAL)
    virtual_pane = project(virtual, inputs(selected_mode=Mode.VIRTUAL))
    assert virtual_pane.mirror_video_size is None
    assert virtual_pane.mirror_video_size_readout == "Unknown"


@pytest.mark.asyncio
async def test_mirror_telemetry_never_becomes_virtual_resolution_candidate(rig: PresenterRig):
    await rig.start()
    virtual_snapshot(rig, "a")
    await rig.settle()
    before = rig.presenter._resolution_choices(RECEIVER_A)
    virtual_snapshot(rig, "a", mirror_video_size=Size(width=1280, height=720))
    await rig.settle()
    after = rig.presenter._resolution_choices(RECEIVER_A)
    assert after == before
    assert not rig.commands_of(ChooseResolution)
    assert not rig.commands_of(ChangeResolution)
```

Add `test_encoded_mirror_size_label_renders_without_commands` to `tests/ui/test_dashboard_widgets.py`.

In `tests/ui/test_dashboard_widgets.py`, extend the existing keyword-only `pane` helper with `mirror_video_size: Size | None = None` and `mirror_video_size_readout: str = "Unknown"`. Pass both values into the returned `PaneState`. Extend its declared imports with `Size`. Render `pane(visible_mode=Mode.MIRROR, mirror_video_size=Size(width=1280, height=720), mirror_video_size_readout="1280 × 720")`, then an Unknown Mirror pane and a Virtual pane. Assert the same `QLabel` has object name `mirrorVideoSizeLabel`, accessible name `Encoded Mirror size`, text `1280 × 720` then `Unknown`, is hidden in Virtual mode, and has `Qt.FocusPolicy.NoFocus` with no text-selection interaction flags. Assert rendering added no command or signal callback.

In `tests/ui/test_presenter.py`, use its existing `virtual_snapshot(prepared, letter="a", **overrides)` unchanged because it already forwards overrides into `PresenterRig.snapshot`. Publish two otherwise identical Virtual snapshots, with telemetry omitted and then `mirror_video_size=Size(width=1280, height=720)`. Settle after each before reading `_resolution_choices`. The two candidate tuples must be identical. Do not install an owned display between those comparisons.

Run: `PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python; QT_QPA_PLATFORM=offscreen "$PYTHON" -m pytest -q tests/ui/test_state_projection.py tests/ui/test_presenter.py tests/ui/test_dashboard_widgets.py -k 'mirror or encoded or resolution' -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t12-red-XXXXXX)"`

### Step 2: Implement the pane and widget without adding a command path

In the existing `project` function, compute `mirror_size` immediately before the final `PaneState` construction. Keep every existing argument in that construction and add the two new keyword arguments using this expression.

```python
mirror_size = snapshot.mirror_video_size if snapshot.mode is Mode.MIRROR else None
mirror_video_size_readout = (
    "Unknown" if mirror_size is None
    else f"{mirror_size.width} × {mirror_size.height}"
)
```

Pass `mirror_video_size=mirror_size` and `mirror_video_size_readout=mirror_video_size_readout` in that existing return statement.

Add a read-only label row in `_build_pane`, render the text in `render_selected`, and set visibility in `_render_editor` or a dedicated render helper based only on `pane.visible_mode`. The presenter passes the pane unchanged. Do not add a signal, button, preference update, or `QComboBox` item for this field. Keep `_resolution_choices`, `_selected_size`, `_decision_for`, `set_resolutions`, `choose_resolution`, and `ChangeResolution` independent.

### Step 3: Verify the UI boundary

```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
QT_QPA_PLATFORM=offscreen "$PYTHON" -m pytest -q tests/ui/test_state_projection.py tests/ui/test_presenter.py tests/ui/test_dashboard_widgets.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t12-green-XXXXXX)"
```

Confirm the dense receiver-list output-size column retains its Virtual meaning and Mirror telemetry cannot affect candidate lists or saved preferences.

### Step 4: Commit

```bash
git add src/airplay_linux/ui/state.py src/airplay_linux/ui/presenter.py src/airplay_linux/ui/window.py tests/ui/test_state_projection.py tests/ui/test_presenter.py tests/ui/test_dashboard_widgets.py
git commit -m "feat(ui): show transient encoded Mirror size"
```

## Task 13: Complete integration coverage and user-facing documentation

**Implementer tier:** Advanced

**Lane/category:** Cross-layer acceptance / documentation / provenance

**Dependencies:** Tasks 6, 7, 10, 11, and 12

**Files:**

- Modify: `README.md:1-50`
- Modify: `docs/operations.md:1-210`
- Modify: `docs/backend-compatibility.md:1-280`
- Modify: `docs/backend-fork.md:1-630`
- Modify: `tests/session/test_lifecycle_regressions.py`
- Modify: `tests/ui_acceptance/test_multireceiver_flow.py`
- Modify: `tests/ui_acceptance/test_matrix.py:54-88,168-195,301-390,598-715`
- Modify: `tests/integration/test_lifecycle_matrix.py`
- Modify: `tests/backend/test_carried_source_patch.py`
- Modify: `tests/backend/test_contract.py`
- Modify: `tests/backend/test_control.py`

**Interfaces:**

- Consumes: the completed Python and Go contracts from Tasks 6 through 12.
- Produces: end-to-end acceptance coverage through `runtime.build_runtime`, composed manager and reconnect handlers, delayed teardown, crash recovery, endpoint and daemon replacement, concurrent target isolation, and UI projection.
- Produces: CLI, operations, backend compatibility, and fork provenance documentation for the fifth patch and target-resolution capability.
- Produces: documentation that distinguishes source geometry, effective fitted capture size, actual encoded size, and transient Mirror readout.
- Produces: documentation of exact cleanup acknowledgement, `already_retired`, cleanup retry, terminal resolution refusal, credential success ordering, and unchanged Virtual behavior.

### Step 1: Add cross-layer acceptance tests

The receiver-local test lives in `tests/ui_acceptance/test_multireceiver_flow.py` and uses its existing `ReceiverId`, `RECEIVER_A`, `RECEIVER_B`, `AcceptanceTransport`, and `build` imports. The typed keys in the example are `ReceiverId(RECEIVER_A)` and `ReceiverId(RECEIVER_B)`.

Replace the undeclared `assembled_rig` with the existing `build` fixture imported from `test_matrix.py`. In `tests/ui_acceptance/test_matrix.py`, declare `AcceptanceTransport.__init__(self, *, ready: bool = True, video_sizes: dict[ReceiverId, Size] | None = None)` and `start_stream(self, destination, source, audio, operation, *, initial_volume=None, mirror_video_policy=MirrorVideoPolicy())`. Its call to `super().start_stream` forwards `mirror_video_policy`. On a configured success, replace the returned handle's `video_size`, update `self.streams[result.value.lease_id]` with that same handle, then emit ready carrying the finalized handle. The inner `build` fixture function `make` adds `mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()` and passes it into `RuntimeConfig` before `build_runtime`.

```python
@pytest.mark.asyncio
async def test_capped_mirror_observation_and_refusal_are_receiver_local(build):
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    transport = AcceptanceTransport(ready=True, video_sizes={
        ReceiverId(RECEIVER_A): Size(width=1280, height=720),
        ReceiverId(RECEIVER_B): Size(width=960, height=540),
    })
    app = await build(transport=transport, mirror_video_policy=policy)
    receiver_a = app.discover("a")
    receiver_b = app.discover("b", address="192.0.2.20")
    await app.settle()
    for receiver in (receiver_a, receiver_b):
        await app.dispatchem(Start(
            receiver_id=receiver.receiver_id,
            request=StartRequest(
                mode=Mode.MIRROR, source=physical(), audio=AudioPolicy(enabled=False),
            ),
        ))
    assert app.state("a").mirror_video_size == Size(width=1280, height=720)
    assert app.state("b").mirror_video_size == Size(width=960, height=540)

    state_b = app.state("b")
    assert isinstance(state_b.stream, StreamHandle)
    failure = app.transport_event(
        TransportEventKind.failed, "b",
        FailurePayload(diagnostic(ErrorCode.unsupported_mode)),
    )
    await transport.stop_stream(state_b.stream, failure.context)
    transport.emit(failure)
    await app.settle()
    assert transport.streams.get(app.state("a").stream.lease_id) == app.state("a").stream
    assert state_b.stream.lease_id not in transport.streams
    assert app.state("b").last_error.code is ErrorCode.unsupported_mode
    assert app.state("b").mirror_video_size is None
    app.select("a")
    await app.settle()
    assert app.widget("mirrorVideoSizeLabel").text() == "1280 × 720"
    app.select("b")
    await app.settle()
    assert app.widget("mirrorVideoSizeLabel").text() == "Unknown"
    assert app.error
```

Add `tests/ui_acceptance/test_multireceiver_flow.py` imports for `FailurePayload` and `Start` from `airplay_linux.domain.messages`, `AudioPolicy`, `MirrorVideoPolicy`, `Size`, and `StartRequest` from `airplay_linux.domain.resources`, and `physical` from `airplay_linux.testing.builders`. Assert `state_b.stream` is a `StreamHandle` before constructing its failure event.

For `test_mirror_policy_survives_composed_lifecycle_continuations`, extend `app_factory` in `tests/integration/test_lifecycle_matrix.py` with the same `mirror_video_policy` parameter and pass it to `RuntimeConfig`. Use its real `build_runtime` manager, `Application.start`, `event`, `retry_tick`, and `AcceptanceTransport` APIs. Start Mirror, confirm a queued mode switch, deliver network loss, replace the discovered endpoint, and retry. Assert each recorded `transport.start_stream` call carries the configured policy while operation and lease identities change. Keep audio-decision and daemon-replacement cases in the same test through `FakeAudioProbe` and the existing registry/event hooks.

Exercise the pending credential acquisition in `test_capped_credential_connected_waits_for_verified_ready` and `test_capped_credential_ready_and_marker_settlement_commute` from Task 10. Keep a separate eventual-success attempt after an oversize terminal attempt. Retain all source, ownership, audio, multi-receiver, and Virtual suites.

### Step 2: Update the documentation with exact contracts

In `README.md`, add this launch example and state omission-as-auto, even dimensions, instance-wide scope, backend capability requirement, actual encoded-size readout, and the non-goals around per-receiver settings and Virtual resolution.

```text
airplay-linux --mirror-max-resolution 1920x1080
```

In `docs/operations.md`, document restart-to-change policy, Unknown size, source versus effective versus encoded size, capped credential ordering, terminal resolution refusal, exact cleanup and RetryCleanup, and the fact that historical target-absence cleanup applies to auto or legacy paths.

In `docs/backend-compatibility.md`, document all three exact control tables, the recognition matrix, independent `target_resolution` capability, canonical argv and secret index, raw request envelopes, strict duplicate-key handling, status failure schema, typed disconnect outcomes, lost-reply completion evidence, and the distinction between public tokens and private authority.

In `docs/backend-fork.md`, add 0005 after 0004, the measured base, the new patch SHA-256, changed production files, the five-token advertisement, the exact ctl table, fit and fallback behavior, actual-size publication, completion evidence lifetime, and the offline producer proof. Do not rewrite historical installed-pair receipts. Label offline proof, prepared pair, installed pair, and live observation separately.

### Step 3: Run the producer, decoder, lifecycle, and UI groups

```bash
export QT_QPA_PLATFORM=offscreen
unset AIRPLAY_LINUX_LIVE_BACKEND AIRPLAY_LINUX_LIVE_KDE AIRPLAY_LINUX_LIVE_HARDWARE
export CGO_ENABLED=0 GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local GOWORK=off GOFLAGS=
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/backend/test_carried_source_patch.py tests/backend/test_carried_target_resolution_patch.py tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_credential_relay.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t13-backend-XXXXXX)"
"$PYTHON" -m pytest -q tests/domain tests/app tests/runtime tests/testing tests/transport tests/session -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t13-session-XXXXXX)"
"$PYTHON" -m pytest -q tests/storage tests/ui tests/ui_acceptance tests/integration tests/acceptance tests/adapter_contracts tests/capture tests/display tests/policy tests/process tests/trust tests/diagnostics -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t13-rest-XXXXXX)"
```

### Step 4: Commit

```bash
git add README.md docs/operations.md docs/backend-compatibility.md docs/backend-fork.md tests/session/test_lifecycle_regressions.py tests/ui_acceptance/test_multireceiver_flow.py tests/ui_acceptance/test_matrix.py tests/integration/test_lifecycle_matrix.py tests/backend/test_carried_source_patch.py tests/backend/test_contract.py tests/backend/test_control.py
git commit -m "docs: document mirror target resolution and carried producer"
```

## Task 14: Prove critical guards with disposable mutations and run final offline verification

**Implementer tier:** Capable

**Lane/category:** Falsifiable regression guards / final verification

**Dependencies:** Task 13

**Files:**

- Create: `tests/acceptance/test_mirror_target_resolution_mutations.py`
- Modify: `tests/backend/test_carried_source_patch.py`
- Modify: `tests/session/test_reconnect.py`
- Modify: `tests/transport/test_doubletake.py`
- Modify: `tests/backend/test_contract.py`
- Modify: `tests/backend/test_control.py`
- Modify: `tests/backend/test_carried_target_resolution_patch.py`
- Modify: `tests/session/test_lifecycle_regressions.py`
- Modify: `tests/storage/test_atomic_records.py`
- Modify: `tests/ui/test_presenter.py`

**Interfaces:**

- Consumes: the completed implementation and exact producer/test interfaces in Tasks 1–13.
- Produces: one mutation record per critical guard with exact function scope, uniquely matched anchor within that scope, concrete collected node IDs, a passing baseline, named behavioral failure, and restored passing control. Every copied-tree collection, baseline, mutant, and restored subprocess runs with `PYTHONDONTWRITEBYTECODE=1`.
- Produces: final evidence for patch hashes, Go traces, readiness/credential event races, exact cleanup, lost-reply/newer-attempt behavior, Virtual compatibility, durable-byte compatibility, and the complete offline suite.
- Repair ownership is limited to the nine named existing test files above and the new mutation test. Do not edit implementation source or vendor patches in the integration checkout. The source-root provenance control may mark only its disposable copied 0005 input. Go guard mutants modify only disposable materialized postimages under the per-mutant temporary directory. Each Go materializer call receives the copied worktree as a persistent canonical `source_root`. The sequential two-guard control deletes the first copied source and its proof destination before materializing the second. Distinct copied-patch sentinel values must survive into compiled Go output from the second source, including when the first helper remains cached.

### Step 1: Add a disposable mutation harness with explicit mappings

Use a copied temporary worktree or extracted module for each mutation. Require a passing baseline, a named behavioral failure for the mutant, and a passing restored control. Do not count collection, import, missing-tool, or pre-existing failures as mutation kills.

```python
import json
import re
import ast
import os
import shutil
import subprocess
import sys
import textwrap
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class GuardMutation:
    name: str
    path: str
    old: str
    new: str
    command: tuple[str, ...]


MUTATIONS = (
    GuardMutation(
        "reconnect_policy",
        "src/airplay_linux/session/reconnect.py",
        "mirror_video_policy=mirror_policy",
        "mirror_video_policy=MirrorVideoPolicy()",
        ("tests/session/test_reconnect.py::test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts",),
    ),
    GuardMutation(
        "original_attempt_id",
        "src/airplay_linux/transport/doubletake.py",
        "attempt_id=stream.attempt_id",
        "attempt_id=str(context.operation_id)",
        ("tests/transport/test_doubletake.py::test_capped_cleanup_uses_original_start_id_not_stop_id",),
    ),
    GuardMutation(
        "exact_acknowledgement_dropped",
        "src/airplay_linux/transport/doubletake.py",
        "resolution_failure_ack=True",
        "resolution_failure_ack=False",
        ("tests/transport/test_doubletake.py::test_capped_ack_retry_after_lost_reply_preserves_newer_attempt",),
    ),
    GuardMutation(
        "duplicate_keys_accepted",
        "src/airplay_linux/backend/control.py",
        "object_pairs_hook=reject_duplicates",
        "object_pairs_hook=dict",
        ("tests/backend/test_control.py::test_resolution_process_response_rejects_duplicate_members[stream-attempt]",),
    ),
    GuardMutation(
        "old_table_token",
        "src/airplay_linux/backend/contract.py",
        "signatures == _RESOLUTION_CTL_COMMANDS",
        "signatures == _VOLUME_CTL_COMMANDS",
        ("tests/backend/test_contract.py::test_target_resolution_third_table_and_token_matrix",),
    ),
    GuardMutation(
        "telemetry_from_source",
        "src/airplay_linux/transport/doubletake.py",
        "video_size=selected_row.video_size",
        "video_size=Size(width=selected_row.source.width, height=selected_row.source.height)",
        ("tests/transport/test_doubletake.py::test_capped_readiness_requires_current_attempt_and_encoded_size",),
    ),
    GuardMutation(
        "foreign_row_refusal",
        "src/airplay_linux/transport/doubletake.py",
        "exact_rows = tuple(item for item in rows if item.attempt_id == attempt_id)",
        "exact_rows = tuple(status.streams)",
        ("tests/transport/test_doubletake.py::test_capped_status_selection_is_target_local",),
    ),
    GuardMutation(
        "foreign_size_checked_before_selection",
        "src/airplay_linux/transport/doubletake.py",
        "selection = select_target_observation(status, stream.target.canonical_host, stream.attempt_id)",
        '''if stream.mirror_video_policy.max_size is not None and any(row.video_size is not None and (row.video_size.width > stream.mirror_video_policy.max_size.width or row.video_size.height > stream.mirror_video_policy.max_size.height) for row in status.streams):
    return _failure(ErrorCode.unsupported_mode)
selection = select_target_observation(status, stream.target.canonical_host, stream.attempt_id)''',
        ("tests/transport/test_doubletake.py::test_capped_status_selection_is_target_local",),
    ),
    GuardMutation(
        "fallback_drops_cap",
        "vendor/doubletake/0005-target-resolution.patch",
        "fitted, err := FitVideoSize(candidate, cfg.MaxResolution)",
        "fitted, err := candidate, error(nil)",
        ("tests/backend/test_carried_target_resolution_patch.py::test_fallback_preserves_cap_trace",),
    ),
    GuardMutation(
        "credential_raw_streaming_success",
        "src/airplay_linux/session/mirror.py",
        "run.streaming_observed_at = self.deps.clock.now()",
        "run.streaming_observed_at = self.deps.clock.now(); self._credential_report(ctx, settlement, report='connected')",
        ("tests/session/test_lifecycle_regressions.py::test_capped_credential_connected_waits_for_verified_ready",),
    ),
    GuardMutation(
        "completion_evidence_evicted",
        "vendor/doubletake/0005-target-resolution.patch",
        "d.resolutionCompleted[key] = completion",
        "if false { d.resolutionCompleted[key] = completion }",
        ("tests/backend/test_carried_target_resolution_patch.py::test_lost_reply_newer_attempt_trace",),
    ),
    GuardMutation(
        "target_absence_cleanup",
        "src/airplay_linux/transport/doubletake.py",
        '''    if result.value.outcome not in {
        "active_stopped", "failure_acknowledged", "already_retired",
    }:
        return _failure(ErrorCode.cleanup_timeout)''',
        '''    if result.value.outcome not in {"active_stopped", "failure_acknowledged", "already_retired"} or any(row.target == stream.target.canonical_host for row in (await self._read_status(stream.daemon, code=ErrorCode.cleanup_timeout)).value.streams):
        return _failure(ErrorCode.cleanup_timeout)''',
        ("tests/transport/test_doubletake.py::test_capped_cleanup_accepts_exact_receipt_with_newer_target_row",),
    ),
    GuardMutation(
        "transient_size_persisted",
        "src/airplay_linux/storage/codecs.py",
        "_fields_of(snapshot, _SESSION_FIELDS)",
        "_fields_of(snapshot, _SESSION_FIELDS + ((\"mirror_video_size\", _SIZE_OR_NONE),))",
        ("tests/storage/test_atomic_records.py::test_mirror_telemetry_does_not_change_session_wire_bytes",),
    ),
    GuardMutation(
        "credential_retry_options",
        "src/airplay_linux/transport/doubletake.py",
        "max_resolution=stream.mirror_video_policy.max_size",
        "max_resolution=None",
        ("tests/transport/test_doubletake.py::test_capped_credential_resume_repeats_start_options",),
    ),
    GuardMutation(
        "target_resolution_preflight_gate",
        "src/airplay_linux/backend/control.py",
        "if has_resolution_options and not features.target_resolution:",
        "if False:",
        ("tests/backend/test_control.py::test_resolution_options_refuse_before_any_io_without_capability",),
    ),
    GuardMutation(
        "source_token_gate_bypassed",
        "src/airplay_linux/backend/contract.py",
        "version = _version(combined)",
        "advertised = advertised | frozenset({'status-source'}); version = _version(combined)",
        ("tests/backend/test_contract.py::test_target_resolution_third_table_and_token_matrix",),
    ),
    GuardMutation(
        "owned_control_gate_bypassed",
        "src/airplay_linux/runtime.py",
        "owned = launcher.production_graph and launcher.available() and ambient_socket is None",
        "owned = True",
        ("tests/backend/test_control.py::test_target_resolution_survives_composition_capability_derivation",),
    ),
    GuardMutation(
        "authority_fence_bypassed",
        "src/airplay_linux/backend/control.py",
        "if requires_dispatch_fence(op) and dispatch_fence is None:",
        "if False:",
        ("tests/backend/test_control.py::test_resolution_mutations_preserve_dispatch_and_daemon_authority_fences",),
    ),
    GuardMutation(
        "duplicate_exact_rows_accepted",
        "src/airplay_linux/transport/doubletake.py",
        "if len(selection.exact_rows) > 1:",
        "if len(selection.exact_rows) > 2:",
        ("tests/transport/test_doubletake.py::test_capped_duplicate_matching_rows_refuse_among_unrelated_streams",),
    ),
    GuardMutation(
        "obsolete_same_codec_group_reused",
        "vendor/doubletake/0005-target-resolution.patch",
        "existing.key == fittedKey",
        "existing.key.codec == fittedKey.codec",
        ("tests/backend/test_carried_target_resolution_patch.py::test_changed_fitted_key_refuses_old_group_trace",),
    ),
    GuardMutation(
        "fit_refreshed_information",
        "vendor/doubletake/0005-target-resolution.patch",
        "fitted, err := FitVideoSize(candidate, cfg.MaxResolution)",
        "fitted, err := candidate, error(nil)",
        ("tests/backend/test_carried_target_resolution_patch.py::test_refresh_preserves_cap_trace",),
    ),
    GuardMutation(
        "fit_digest_retry",
        "vendor/doubletake/0005-target-resolution.patch",
        "fitted, err := FitVideoSize(candidate, cfg.MaxResolution)",
        "fitted, err := candidate, error(nil)",
        ("tests/backend/test_carried_target_resolution_patch.py::test_digest_preserves_cap_trace",),
    ),
    GuardMutation(
        "ready_before_final_handle",
        "src/airplay_linux/transport/doubletake.py",
        '''    stream.readiness_observation = selected_row
    stream.handle = replace(stream.handle, video_size=selected_row.video_size)
    stream.ready = True
    self._emit(stream, TransportEventKind.ready, payload)''',
        '''    stream.ready = True
    self._emit(stream, TransportEventKind.ready, payload)
    stream.readiness_observation = selected_row
    stream.handle = replace(stream.handle, video_size=selected_row.video_size)''',
        ("tests/transport/test_doubletake.py::test_capped_final_handle_is_identical_in_ready_result_and_cleanup",),
    ),
    GuardMutation(
        "completed_pair_checked_after_active_target",
        "vendor/doubletake/0005-target-resolution.patch",
        "if _, ok := d.resolutionCompleted[key]; ok {",
        "if _, ok := d.resolutionCompleted[key]; ok && d.streams[target] == nil {",
        ("tests/backend/test_carried_target_resolution_patch.py::test_lost_reply_newer_attempt_trace",),
    ),
    GuardMutation(
        "completion_evicted_when_new_attempt_starts",
        "vendor/doubletake/0005-target-resolution.patch",
        "connectKey := resolutionAttemptKey{target: target, attemptID: request.AttemptID}",
        "for completedKey := range d.resolutionCompleted { if completedKey.target == target { delete(d.resolutionCompleted, completedKey) } }; connectKey := resolutionAttemptKey{target: target, attemptID: request.AttemptID}",
        ("tests/backend/test_carried_target_resolution_patch.py::test_lost_reply_newer_attempt_trace",),
    ),
    GuardMutation(
        "unknown_attempt_returns_retired",
        "vendor/doubletake/0005-target-resolution.patch",
        "return disconnectResponse(request, DisconnectAttemptMismatch, false)",
        "return disconnectResponse(request, DisconnectAlreadyRetired, true)",
        ("tests/backend/test_carried_target_resolution_patch.py::test_unknown_attempt_mismatch_trace",),
    ),
    GuardMutation(
        "virtual_candidate_uses_mirror_telemetry",
        "src/airplay_linux/ui/presenter.py",
        '''            snapshot.accepted_resolution,
            snapshot.observed_resolution,''',
        '''            snapshot.mirror_video_size,
            snapshot.accepted_resolution,
            snapshot.observed_resolution,''',
        ("tests/ui/test_presenter.py::test_mirror_telemetry_never_becomes_virtual_resolution_candidate",),
    ),
)


EXPECTED_FAILURES = {
    "reconnect_policy": 'second["mirror_video_policy"] == {"max_size": {"width": 1920, "height": 1080}}',
    "original_attempt_id": 'call["payload"]["attempt_id"] == str(handle.start_operation_id)',
    "exact_acknowledgement_dropped": 'all(call["payload"]["resolution_failure_ack"] is True for call in calls)',
    "duplicate_keys_accepted": "isinstance(rejected, Err)",
    "old_table_token": "features.target_resolution is True",
    "telemetry_from_source": "result.value.video_size == Size(width=1280, height=720)",
    "foreign_row_refusal": "assert isinstance(result, Ok)",
    "foreign_size_checked_before_selection": "assert isinstance(result, Ok)",
    "fallback_drops_cap": "fallback_effective_width_exceeded_maximum",
    "credential_raw_streaming_success": "pending.credential_prompt.report is None",
    "completion_evidence_evicted": "completion_evidence_missing",
    "target_absence_cleanup": "isinstance(result, Ok)",
    "transient_size_persisted": "encode_session(with_size) == encode_session(base)",
    "credential_retry_options": 'seen["payload"].max_resolution == policy.max_size',
    "target_resolution_preflight_gate": "result.error.code is ErrorCode.unsupported_operation",
    "source_token_gate_bypassed": "reduced.target_resolution is False",
    "owned_control_gate_bypassed": "denied.owned_daemon_control is False",
    "authority_fence_bypassed": "isinstance(result, Err)",
    "duplicate_exact_rows_accepted": "not any(event.kind is TransportEventKind.ready for event in h.events)",
    "obsolete_same_codec_group_reused": "changed_fitted_key_reused",
    "fit_refreshed_information": "refresh_effective_width_exceeded_maximum",
    "fit_digest_retry": "digest_effective_width_exceeded_maximum",
    "ready_before_final_handle": "ready.stream == result.value",
    "completed_pair_checked_after_active_target": "completed_attempt_checked_after_active_target",
    "completion_evicted_when_new_attempt_starts": "completion_evidence_missing",
    "unknown_attempt_returns_retired": "unknown_attempt_not_mismatch",
    "virtual_candidate_uses_mirror_telemetry": "after == before",
}

# Scope is resolved to one complete Python AST function or one complete Go
# production declaration materialized from the 0001..0005 patch postimages.
SCOPES = {
    "reconnect_policy": ("python", "ReconnectLifecycle._begin_stream"),
    "original_attempt_id": ("python", "DoubleTakeTransport._stop_owned"),
    "exact_acknowledgement_dropped": ("python", "DoubleTakeTransport._stop_owned"),
    "duplicate_keys_accepted": ("python", "PublishedDoubletakeControl._response_object"),
    "old_table_token": ("python", "features_from_help"),
    "telemetry_from_source": ("python", "DoubleTakeTransport._claim_streaming_readiness"),
    "foreign_row_refusal": ("python", "select_target_observation"),
    "foreign_size_checked_before_selection": ("python", "DoubleTakeTransport._select_readiness_row"),
    "fallback_drops_cap": ("go", "func (c *AirPlayClient) setupMirrorSession("),
    "credential_raw_streaming_success": ("python", "MirrorLifecycle._credential_effect"),
    "completion_evidence_evicted": ("go", "func (d *Daemon) handleDisconnect("),
    "target_absence_cleanup": ("python", "DoubleTakeTransport._stop_owned"),
    "transient_size_persisted": ("python", "encode_session"),
    "credential_retry_options": ("python", "DoubleTakeTransport.submit_credential"),
    "target_resolution_preflight_gate": ("python", "PublishedDoubletakeProfile.try_argv"),
    "source_token_gate_bypassed": ("python", "features_from_help"),
    "owned_control_gate_bypassed": ("python", "derive_composition_capabilities"),
    "authority_fence_bypassed": ("python", "PublishedDoubletakeControl.request"),
    "duplicate_exact_rows_accepted": ("python", "DoubleTakeTransport._select_readiness_row"),
    "obsolete_same_codec_group_reused": ("go", "func (d *Daemon) connectAndStream("),
    "fit_refreshed_information": ("go", "func (c *AirPlayClient) setupMirrorSession("),
    "fit_digest_retry": ("go", "func (c *AirPlayClient) setupMirrorSession("),
    "ready_before_final_handle": ("python", "DoubleTakeTransport._claim_streaming_readiness"),
    "completed_pair_checked_after_active_target": ("go", "func (d *Daemon) handleDisconnect("),
    "completion_evicted_when_new_attempt_starts": ("go", "func (d *Daemon) handleConnect("),
    "unknown_attempt_returns_retired": ("go", "func (d *Daemon) handleDisconnect("),
    "virtual_candidate_uses_mirror_telemetry": ("python", "Presenter._resolution_choices"),
}

GO_PROOF_PATHS = {
    "fallback_drops_cap": "internal/airplay/carried.go",
    "completion_evidence_evicted": "internal/daemon/carried.go",
    "obsolete_same_codec_group_reused": "internal/daemon/carried.go",
    "fit_refreshed_information": "internal/airplay/carried.go",
    "fit_digest_retry": "internal/airplay/carried.go",
    "completed_pair_checked_after_active_target": "internal/daemon/carried.go",
    "completion_evicted_when_new_attempt_starts": "internal/daemon/carried.go",
    "unknown_attempt_returns_retired": "internal/daemon/carried.go",
}

GO_TEST_CASES = {
    "fallback_drops_cap": (
        "internal/airplay",
        "^TestResolutionFitAfterRefreshFallbackAndDigestRetry$/^fallback$",
    ),
    "fit_refreshed_information": (
        "internal/airplay",
        "^TestResolutionFitAfterRefreshFallbackAndDigestRetry$/^refresh$",
    ),
    "fit_digest_retry": (
        "internal/airplay",
        "^TestResolutionFitAfterRefreshFallbackAndDigestRetry$/^digest$",
    ),
    "obsolete_same_codec_group_reused": (
        "internal/daemon",
        "^TestResolutionCaptureGroupsAndEncodedSize$/^changed_fitted_key$",
    ),
    "completion_evidence_evicted": (
        "internal/daemon", "^TestDisconnectAttemptLostReplyThenNewerAttempt$",
    ),
    "completed_pair_checked_after_active_target": (
        "internal/daemon", "^TestDisconnectAttemptLostReplyThenNewerAttempt$",
    ),
    "completion_evicted_when_new_attempt_starts": (
        "internal/daemon", "^TestDisconnectAttemptLostReplyThenNewerAttempt$",
    ),
    "unknown_attempt_returns_retired": (
        "internal/daemon", "^TestDisconnectUnknownAttemptDoesNotMutate$",
    ),
}

GO_SELECTED_TESTS = {
    "fallback_drops_cap": "TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback",
    "fit_refreshed_information": "TestResolutionFitAfterRefreshFallbackAndDigestRetry/refresh",
    "fit_digest_retry": "TestResolutionFitAfterRefreshFallbackAndDigestRetry/digest",
    "obsolete_same_codec_group_reused": "TestResolutionCaptureGroupsAndEncodedSize/changed_fitted_key",
    "completion_evidence_evicted": "TestDisconnectAttemptLostReplyThenNewerAttempt",
    "completed_pair_checked_after_active_target": "TestDisconnectAttemptLostReplyThenNewerAttempt",
    "completion_evicted_when_new_attempt_starts": "TestDisconnectAttemptLostReplyThenNewerAttempt",
    "unknown_attempt_returns_retired": "TestDisconnectUnknownAttemptDoesNotMutate",
}

CONCRETE_NODE_IDS = {
    "reconnect_policy": (
        "tests/session/test_reconnect.py::test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts[endpoint-generation]",
        "tests/session/test_reconnect.py::test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts[daemon-instance]",
    ),
}


def selected_nodes(mutation: GuardMutation) -> tuple[str, ...]:
    return CONCRETE_NODE_IDS.get(mutation.name, mutation.command)


def collect_guard_node(root: Path, mutation: GuardMutation) -> subprocess.CompletedProcess[str]:
    nodes = selected_nodes(mutation)
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", *nodes],
        cwd=root, env=environment, text=True, capture_output=True, check=False,
    )
    actual = tuple(line.strip() for line in result.stdout.splitlines()
                   if line.strip().startswith("tests/") and "::" in line)
    assert result.returncode == 0, result.stdout + result.stderr
    assert actual == nodes, (nodes, actual, result.stdout)
    return result


def materialize_go_scope(root: Path, mutation: GuardMutation) -> Path:
    proof_root = root / ".resolution-proof"
    backend = root / "tests" / "backend"
    sys.path.insert(0, str(backend))
    try:
        from carried_target_resolution_proof import materialize_carried_resolution_proof
    finally:
        sys.path.remove(str(backend))
    materialize_carried_resolution_proof(proof_root, source_root=root)
    return proof_root / GO_PROOF_PATHS[mutation.name]


def mutation_source_path(root: Path, mutation: GuardMutation) -> Path:
    language, _scope = SCOPES[mutation.name]
    if language == "go":
        return materialize_go_scope(root, mutation)
    return root / mutation.path


GUARD_OBSERVER = r'''import json
import os
from pathlib import Path
import pytest

records = []

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    yield
    if call.when != "call" or call.excinfo is None:
        return
    entry = call.excinfo.traceback[-1]
    records.append({
        "nodeid": item.nodeid,
        "when": call.when,
        "exception_type": call.excinfo.typename,
        "assertion_message": str(call.excinfo.value),
        "statement": str(entry.statement),
        "path": str(entry.path),
    })

def pytest_sessionfinish(session, exitstatus):
    Path(os.environ["GUARD_REPORT_PATH"]).write_text(json.dumps(records))
'''


GO_RUN_LINE = re.compile(r"^=== RUN   (?P<test>\S+)$")
GO_FAIL_LINE = re.compile(
    r"^(?P<indent> *)--- FAIL: (?P<test>\S+) \([^()\r\n]+\)$"
)
GO_FAILURE_LINE = re.compile(
    r"^    (?:(?P<test>\S+): )?"
    r"(?P<file>[^\s:]+_test[.]go):(?P<line>[1-9][0-9]*): "
    r"(?P<diagnostic>[^\r\n]+)$"
)


def _normalize_pytest_assertion_message(message: str) -> str:
    """Remove pytest's two-space rewrite prefix from the complete Go failure block."""
    lines = message.splitlines()
    run_index = next(
        (index for index, line in enumerate(lines) if line.startswith("  === RUN   ")),
        None,
    )
    if run_index is None:
        return message
    fail_indices = [
        index for index in range(run_index + 1, len(lines))
        if GO_FAIL_LINE.fullmatch(lines[index]) is not None
    ]
    if not fail_indices:
        return message
    block = lines[run_index:fail_indices[-1] + 1]
    if any(not line.startswith("  ") for line in block):
        return message
    normalized = lines[:run_index] + [line[2:] for line in block] + lines[fail_indices[-1] + 1:]
    return "\n".join(normalized)


def go_behavior_failure_matches(
    record: dict[str, object], expected_failure: str, selected_test: str,
) -> bool:
    """Match one exact top-level or nested Go failure and its diagnostic."""
    if record.get("when") != "call" or record.get("exception_type") != "AssertionError":
        return False
    message = record.get("assertion_message")
    if not isinstance(message, str):
        return False
    if any(marker in message for marker in ("[build failed]", "ModuleNotFoundError", "setup failed")):
        return False
    lines = _normalize_pytest_assertion_message(message).splitlines()
    runs = [(index, match) for index, line in enumerate(lines)
            if (match := GO_RUN_LINE.fullmatch(line)) is not None]
    failures = [(index, match) for index, line in enumerate(lines)
                if (match := GO_FAIL_LINE.fullmatch(line)) is not None]
    if not selected_test or any(not part for part in selected_test.split("/")):
        return False
    if "/" in selected_test:
        parent, child = selected_test.split("/", 1)
        if "/" in child or [match.group("test") for _, match in runs] != [parent, selected_test]:
            return False
        parent_failures = [(index, match) for index, match in failures
                           if match.group("test") == parent]
        child_failures = [(index, match) for index, match in failures
                          if match.group("test") == selected_test]
        if len(failures) != 2 or len(parent_failures) != 1 or len(child_failures) != 1:
            return False
        if parent_failures[0][1].group("indent") or not child_failures[0][1].group("indent"):
            return False
        if parent_failures[0][0] <= runs[1][0]:
            return False
        run_index = runs[1][0]
        fail_index = child_failures[0][0]
    else:
        if [match.group("test") for _, match in runs] != [selected_test]:
            return False
        if len(failures) != 1 or failures[0][1].group("test") != selected_test:
            return False
        if failures[0][1].group("indent"):
            return False
        run_index, fail_index = runs[0][0], failures[0][0]
    if fail_index <= run_index:
        return False
    diagnostics = [
        match for index, line in enumerate(lines)
        if run_index < index < fail_index
        and (match := GO_FAILURE_LINE.fullmatch(line)) is not None
    ]
    if len(diagnostics) != 1:
        return False
    diagnostic = diagnostics[0]
    return (
        diagnostic.group("test") in (None, selected_test)
        and diagnostic.group("diagnostic") == expected_failure
    )


def test_pytest_assertion_message_normalization_boundaries():
    plain = (
        "internal/airplay:\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback\n"
        "    TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback: carried_test.go:4: "
        "fallback_effective_width_exceeded_maximum\n"
        "--- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry (0.00s)\n"
        "    --- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback (0.00s)"
    )
    rewritten = (
        "internal/airplay:\n"
        "  === RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry\n"
        "  === RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback\n"
        "      TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback: carried_test.go:4: "
        "fallback_effective_width_exceeded_maximum\n"
        "  --- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry (0.00s)\n"
        "      --- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback (0.00s)\n"
        "\n"
        "assert 1 == 0"
    )
    mixed = rewritten.replace(
        "      --- FAIL:", " --- FAIL:", 1,
    )
    assert _normalize_pytest_assertion_message(plain) == plain
    assert _normalize_pytest_assertion_message(rewritten) == plain + "\n\nassert 1 == 0"
    assert "    TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback: carried_test.go:4:" in _normalize_pytest_assertion_message(rewritten)
    assert _normalize_pytest_assertion_message(mixed) == mixed


def _run_observed_pytest(root: Path, source: str) -> tuple[subprocess.CompletedProcess[str], list[dict[str, object]]]:
    root.mkdir(parents=True)
    (root / "guard_observer.py").write_text(GUARD_OBSERVER)
    (root / "test_selected.py").write_text(source)
    report = root / "guard-call-report.json"
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "guard_observer", "-q",
         "test_selected.py", "--basetemp", str(root / "pytest")],
        cwd=root,
        env={**os.environ, "PYTHONPATH": str(root),
             "GUARD_REPORT_PATH": str(report), "PYTHONDONTWRITEBYTECODE": "1"},
        capture_output=True, text=True, check=False,
    )
    return result, json.loads(report.read_text())


def test_go_observer_matcher_accepts_only_a_real_behavior_assertion(tmp_path):
    expected = "fallback_effective_width_exceeded_maximum"
    parent = "TestResolutionFitAfterRefreshFallbackAndDigestRetry"
    selected_subtest = parent + "/fallback"
    behavior_output = (
        "internal/airplay:\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback\n"
        "    TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback: carried_test.go:4: "
        "fallback_effective_width_exceeded_maximum\n"
        "--- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry (0.00s)\n"
        "    --- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback (0.00s)\n"
    )
    direct_filename_output = behavior_output.replace(
        "    TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback: carried_test.go:4: ",
        "    carried_test.go:4: ",
    )
    top_level_test = "TestResolutionObserverControl"
    top_level_output = (
        "internal/daemon:\n"
        "=== RUN   TestResolutionObserverControl\n"
        "    TestResolutionObserverControl: carried_test.go:88: "
        "fallback_effective_width_exceeded_maximum\n"
        "--- FAIL: TestResolutionObserverControl (0.00s)\n"
    )
    different_output = behavior_output.replace(
        "fallback_effective_width_exceeded_maximum", "different_go_assertion",
    )
    wrong_subtest_output = (
        "internal/airplay:\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry/other\n"
        "    TestResolutionFitAfterRefreshFallbackAndDigestRetry/other: carried_test.go:4: "
        "fallback_effective_width_exceeded_maximum\n"
        "--- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry (0.00s)\n"
        "    --- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry/other (0.00s)\n"
    )
    parent_failure_output = (
        "internal/airplay:\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry\n"
        "=== RUN   TestResolutionFitAfterRefreshFallbackAndDigestRetry/fallback\n"
        "    carried_test.go:4: fallback_effective_width_exceeded_maximum\n"
        "--- FAIL: TestResolutionFitAfterRefreshFallbackAndDigestRetry (0.00s)\n"
    )
    build_output = (
        "[build failed]\n"
        "internal/airplay:\n"
        "carried.go:47: undefined: FitVideoSize\n"
        "fallback_effective_width_exceeded_maximum\n"
    )
    source_context_output = (
        "tests/backend/test_carried_target_resolution_patch.py:47: "
        "assert trace == 'fallback_effective_width_exceeded_maximum'\n"
    )

    def assertion_source(output):
        return (
            "def test_selected():\n"
            "    result = type('CommandResult', (), {'returncode': 1})()\n"
            f"    assert result.returncode == 0, {output!r}\n"
        )

    cases = {
        "behavior-go114": assertion_source(behavior_output),
        "behavior-direct-filename": assertion_source(direct_filename_output),
        "behavior-top-level": assertion_source(top_level_output),
        "different-go": assertion_source(different_output),
        "wrong-subtest": assertion_source(wrong_subtest_output),
        "parent-failure-only": assertion_source(parent_failure_output),
        "build": assertion_source(build_output),
        "import": (
            "def test_selected():\n"
            "    raise ModuleNotFoundError('fallback_effective_width_exceeded_maximum')\n"
        ),
        "setup": (
            "def setup_function():\n"
            "    raise RuntimeError('setup failed: fallback_effective_width_exceeded_maximum')\n"
            "\ndef test_selected():\n"
            "    pass\n"
        ),
        "source-context": assertion_source(source_context_output),
    }
    for name, source in cases.items():
        result, records = _run_observed_pytest(tmp_path / name, source)
        assert result.returncode == 1
        selected = [
            item for item in records
            if item["nodeid"] == "test_selected.py::test_selected"
        ]
        if name.startswith("behavior-"):
            rendered = result.stdout + result.stderr
            assert "AssertionError" in rendered
            assert expected in rendered
            assert "test_selected.py::test_selected" in rendered
            assert len(selected) == 1
            record = selected[0]
            assert record["when"] == "call"
            assert record["exception_type"] == "AssertionError"
            assert record["assertion_message"] != (
                top_level_output if name == "behavior-top-level" else behavior_output
            )
            normalized_lines = _normalize_pytest_assertion_message(
                record["assertion_message"],
            ).splitlines()
            if name == "behavior-top-level":
                assert "\n  === RUN   " + top_level_test in record["assertion_message"]
                assert "\n  --- FAIL: " + top_level_test in record["assertion_message"]
                assert normalized_lines[:len(top_level_output.splitlines())] == top_level_output.splitlines()
                assert go_behavior_failure_matches(record, expected, top_level_test)
            else:
                assert "\n  === RUN   " + parent in record["assertion_message"]
                assert "\n  === RUN   " + selected_subtest in record["assertion_message"]
                assert "\n  --- FAIL: " + parent in record["assertion_message"]
                assert "\n      --- FAIL: " + selected_subtest in record["assertion_message"]
                expected_output = behavior_output if name == "behavior-go114" else direct_filename_output
                assert normalized_lines[:len(expected_output.splitlines())] == expected_output.splitlines()
                assert go_behavior_failure_matches(record, expected, selected_subtest)
        else:
            assert all(
                item["nodeid"] == "test_selected.py::test_selected"
                and item["when"] == "call"
                for item in selected
            )
            assert not any(
                go_behavior_failure_matches(item, expected, selected_subtest)
                for item in selected
            )


def run_guard(root: Path, mutation: GuardMutation) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    environment["PYTHONDONTWRITEBYTECODE"] = "1"
    environment["PYTHONPATH"] = os.pathsep.join((str(root / "src"), str(root / "tests" / "backend")))
    environment["GUARD_REPORT_PATH"] = str(root / "guard-call-report.json")
    (root / "guard_observer.py").write_text(GUARD_OBSERVER)
    (root / "guard-call-report.json").unlink(missing_ok=True)
    if SCOPES[mutation.name][0] == "go":
        environment["AIRPLAY_RESOLUTION_PROOF_ROOT"] = str(root / ".resolution-proof")
        environment["AIRPLAY_RESOLUTION_SOURCE_ROOT"] = str(root)
        package, test_case = GO_TEST_CASES[mutation.name]
        environment["AIRPLAY_RESOLUTION_GO_PACKAGE"] = package
        environment["AIRPLAY_RESOLUTION_GO_CASE"] = test_case
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "guard_observer", "-q", *selected_nodes(mutation),
         "--basetemp", str(root / "pytest")],
        cwd=root, env=environment, text=True, capture_output=True, check=False,
    )


def python_function_scope(source: str, qualified_name: str) -> tuple[str, int, int]:
    tree = ast.parse(source)
    parts = qualified_name.split(".")
    nodes = tree.body
    current = None
    for part in parts:
        current = next((node for node in nodes
                        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                        and node.name == part), None)
        assert current is not None, f"scope not found: {qualified_name}"
        nodes = current.body if isinstance(current, ast.ClassDef) else []
    start_line = min([current.lineno, *(item.lineno for item in getattr(current, "decorator_list", ()))])
    lines = source.splitlines(keepends=True)
    start = sum(len(line) for line in lines[:start_line - 1])
    end = sum(len(line) for line in lines[:current.end_lineno])
    return source[start:end], start, end


def replace_python_scope(source: str, old: str, new: str) -> str:
    if "\n" not in old:
        assert source.count(old) == 1, "function expression anchor is not unique"
        position = source.index(old)
        line_start = source.rfind("\n", 0, position) + 1
        indent = source[line_start:position]
        if "\n" in new:
            assert not indent.strip(), "multiline replacement must start at a statement"
            new = new.replace("\n", "\n" + indent)
        return source[:position] + new + source[position + len(old):]
    anchor = textwrap.dedent(old)
    replacement = textwrap.dedent(new)
    lines = source.splitlines(keepends=True)
    matches = []
    offset = 0
    for line in lines:
        indent = line[:len(line) - len(line.lstrip(" \t"))]
        candidate = textwrap.indent(anchor, indent)
        if source.startswith(candidate, offset):
            matches.append((offset, candidate, indent))
        offset += len(line)
    assert len(matches) == 1, "function statement-sequence anchor is not unique"
    offset, candidate, indent = matches[0]
    return source[:offset] + textwrap.indent(replacement, indent) + source[offset + len(candidate):]


def apply_mutation(root: Path, mutation: GuardMutation) -> Path:
    language, scope = SCOPES[mutation.name]
    source_path = mutation_source_path(root, mutation)
    source = source_path.read_text(encoding="utf-8")
    if language == "python":
        scoped, start, end = python_function_scope(source, scope)
        changed = replace_python_scope(scoped, mutation.old, mutation.new)
        updated = source[:start] + changed + source[end:]
        ast.parse(updated)
    else:
        backend = root / "tests" / "backend"
        sys.path.insert(0, str(backend))
        try:
            from carried_target_resolution_proof import extract_go_declaration
        finally:
            sys.path.remove(str(backend))
        scoped = extract_go_declaration(source, scope)
        assert scoped.count(mutation.old) == 1, f"materialized Go scope anchor mismatch: {mutation.name}"
        changed = scoped.replace(mutation.old, mutation.new, 1)
        assert source.count(scoped) == 1, f"materialized declaration mismatch: {mutation.name}"
        updated = source.replace(scoped, changed, 1)
    source_path.write_text(updated, encoding="utf-8")
    return source_path


def verify_guard(root: Path, mutation: GuardMutation, expected_failure: str) -> None:
    collect_guard_node(root, mutation)
    source_path = mutation_source_path(root, mutation)
    original = source_path.read_bytes()
    baseline = run_guard(root, mutation)
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    try:
        changed_path = apply_mutation(root, mutation)
        assert changed_path == source_path
        if SCOPES[mutation.name][0] == "go":
            package, _case = GO_TEST_CASES[mutation.name]
            built = subprocess.run(
                [shutil.which("go"), "test", "-run", "^$", "."],
                cwd=root / ".resolution-proof" / package,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CGO_ENABLED": "0", "GOPROXY": "off", "GOSUMDB": "off",
                     "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": ""},
                capture_output=True, text=True, timeout=120, check=False,
            )
            assert built.returncode == 0, built.stdout + built.stderr
        mutant = run_guard(root, mutation)
        output = mutant.stdout + mutant.stderr
        assert mutant.returncode == 1, f"mutant survived or setup failed: {mutation.name}: {output}"
        failures = json.loads((root / "guard-call-report.json").read_text())
        eligible = [item for item in failures if item["nodeid"] in selected_nodes(mutation)
                    and item["exception_type"] == "AssertionError"]
        assert eligible, output
        if SCOPES[mutation.name][0] == "go":
            assert any(
                go_behavior_failure_matches(
                    item, expected_failure, GO_SELECTED_TESTS[mutation.name],
                )
                for item in eligible
            ), (mutation.name, expected_failure, eligible, output)
        else:
            wanted = " ".join(expected_failure.split())
            assert any(wanted in " ".join(item["statement"].split()) for item in eligible), failures
    finally:
        source_path.write_bytes(original)
    restored = run_guard(root, mutation)
    assert restored.returncode == 0, restored.stdout + restored.stderr


def test_ready_order_equal_length_same_second_mutation_changes_and_restores(tmp_path):
    mutation = next(item for item in MUTATIONS if item.name == "ready_before_final_handle")
    assert len(mutation.old.encode("utf-8")) == len(mutation.new.encode("utf-8"))
    source_root = Path(__file__).resolve().parents[2]
    copied_root = tmp_path / "ready-order"
    shutil.copytree(
        source_root, copied_root,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
    )
    source_path = mutation_source_path(copied_root, mutation)
    original = source_path.read_bytes()
    same_second = int(time.time())
    try:
        os.utime(source_path, (same_second, same_second))
        assert source_path.stat().st_mtime_ns // 1_000_000_000 == same_second
        baseline = run_guard(copied_root, mutation)
        assert baseline.returncode == 0, baseline.stdout + baseline.stderr
        apply_mutation(copied_root, mutation)
        os.utime(source_path, (same_second, same_second))
        assert source_path.stat().st_mtime_ns // 1_000_000_000 == same_second
        mutant = run_guard(copied_root, mutation)
        assert mutant.returncode == 1, mutant.stdout + mutant.stderr
        assert EXPECTED_FAILURES[mutation.name] in mutant.stdout + mutant.stderr
    finally:
        source_path.write_bytes(original)
        os.utime(source_path, (same_second, same_second))
    assert source_path.stat().st_mtime_ns // 1_000_000_000 == same_second
    restored = run_guard(copied_root, mutation)
    assert restored.returncode == 0, restored.stdout + restored.stderr


def mark_copied_resolution_source(root: Path, marker: str) -> None:
    patch = root / "vendor" / "doubletake" / "0005-target-resolution.patch"
    lines = patch.read_text(encoding="utf-8").splitlines(keepends=True)
    declaration = 'var ErrResolutionUnsupported = errors.New("resolution unsupported")'
    matches = [index for index, line in enumerate(lines)
               if line.startswith("+") and line[1:].strip() == declaration]
    assert len(matches) == 1, "copied source sentinel declaration must be unique"
    index = matches[0]
    lines[index] = lines[index].replace('"resolution unsupported"', json.dumps(marker), 1)
    patch.write_text("".join(lines), encoding="utf-8")


def assert_compiled_source_marker(root: Path, marker: str) -> str:
    proof = root / ".resolution-proof"
    package = proof / "internal" / "airplay"
    carried = (package / "carried.go").read_text(encoding="utf-8")
    assert f"errors.New({json.dumps(marker)})" in carried
    probe = package / "explicit_source_root_test.go"
    probe.write_text(
        'package airplay\nimport ("fmt"; "testing")\n'
        'func TestExplicitSourceRootSentinel(t *testing.T) {\n'
        f'    want := {json.dumps(marker)}\n'
        '    if got := ErrResolutionUnsupported.Error(); got != want {\n'
        '        t.Fatalf("source_root_sentinel_mismatch got=%q want=%q", got, want)\n'
        '    }\n'
        '    fmt.Println("SOURCE_ROOT_SENTINEL=" + ErrResolutionUnsupported.Error())\n'
        '}\n', encoding="utf-8",
    )
    go = shutil.which("go")
    assert go is not None, "Go toolchain is required for the source-root control"
    result = subprocess.run(
        [go, "test", "-count=1", "-run", "^TestExplicitSourceRootSentinel$", "-v", "."],
        cwd=package,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CGO_ENABLED": "0",
             "GOPROXY": "off", "GOSUMDB": "off", "GOTOOLCHAIN": "local",
             "GOWORK": "off", "GOFLAGS": ""},
        capture_output=True, text=True, timeout=120, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    derived = [line.removeprefix("SOURCE_ROOT_SENTINEL=")
               for line in result.stdout.splitlines() if line.startswith("SOURCE_ROOT_SENTINEL=")]
    assert derived == [marker], (derived, result.stdout)
    return derived[0]


def test_two_go_guards_use_explicit_persistent_source_roots_sequentially(tmp_path):
    repository = Path(__file__).resolve().parents[2]
    cases = ("fallback_drops_cap", "completion_evidence_evicted")
    markers = ("resolution unsupported copied-root-A", "resolution unsupported copied-root-B")
    module_names = ("carried_target_resolution_proof", "test_carried_source_patch")
    previous_modules = {name: sys.modules.pop(name, None) for name in module_names}
    manifests, derived_markers = [], []
    first_root = tmp_path / "source-root-0"
    cached_helper = None
    try:
        for index, mutation_name in enumerate(cases):
            copied_root = tmp_path / f"source-root-{index}"
            if index == 1:
                assert not first_root.exists()
                assert not (first_root / ".resolution-proof").exists()
                assert cached_helper is sys.modules["carried_target_resolution_proof"]
            shutil.copytree(
                repository, copied_root,
                ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
            )
            mark_copied_resolution_source(copied_root, markers[index])
            mutation = next(item for item in MUTATIONS if item.name == mutation_name)
            materialize_go_scope(copied_root, mutation)
            module = sys.modules["carried_target_resolution_proof"]
            if index == 0:
                cached_helper = module
                assert Path(module.__file__).resolve().is_relative_to(first_root.resolve())
            else:
                assert module is cached_helper
                assert not Path(module.__file__).exists()
            manifest = copied_root / ".resolution-proof" / "source-root.txt"
            assert manifest.read_text() == str(copied_root.resolve())
            manifests.append(manifest.read_text())
            derived_markers.append(assert_compiled_source_marker(copied_root, markers[index]))
            verify_guard(copied_root, mutation, EXPECTED_FAILURES[mutation.name])
            if index == 0:
                shutil.rmtree(first_root)
                assert not first_root.exists()
        assert manifests[0] != manifests[1]
        assert derived_markers == list(markers)
    finally:
        for name in module_names:
            sys.modules.pop(name, None)
            if previous_modules[name] is not None:
                sys.modules[name] = previous_modules[name]
        for index in range(2):
            shutil.rmtree(tmp_path / f"source-root-{index}", ignore_errors=True)


def test_go_mutation_package_mapping_is_complete_and_consistent():
    go_names = tuple(mutation.name for mutation in MUTATIONS
                     if SCOPES[mutation.name][0] == "go")
    assert len(go_names) == len(set(go_names)) == 8
    assert set(go_names) == set(GO_TEST_CASES) == set(GO_PROOF_PATHS) == set(GO_SELECTED_TESTS)
    for name in go_names:
        assert type(GO_TEST_CASES[name]) is tuple and len(GO_TEST_CASES[name]) == 2
        package, selector = GO_TEST_CASES[name]
        assert Path(GO_PROOF_PATHS[name]).parent.as_posix() == package
        assert selector == "/".join(
            "^" + re.escape(part) + "$" for part in GO_SELECTED_TESTS[name].split("/")
        )


def test_go_guards_reach_mapped_package_before_matcher(tmp_path, monkeypatch):
    test_go_mutation_package_mapping_is_complete_and_consistent()
    repository = Path(__file__).resolve().parents[2]
    copied_root = tmp_path / "go-routing"
    shutil.copytree(
        repository, copied_root,
        ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
    )
    backend = copied_root / "tests" / "backend"
    sys.path.insert(0, str(backend))
    try:
        from carried_target_resolution_proof import (
            carried_target_resolution_traces, materialize_carried_resolution_proof,
        )
    finally:
        sys.path.remove(str(backend))
    proof_root = copied_root / ".resolution-proof"
    materialize_carried_resolution_proof(proof_root, source_root=copied_root)
    original_sources = {path.relative_to(proof_root): path.read_bytes()
                        for path in proof_root.rglob("*.go")}
    assert original_sources
    go = shutil.which("go")
    assert go is not None, "Go toolchain is required for the package-routing control"
    packages = ("internal/airplay", "internal/daemon", "cmd/doubletake-ctl",
                "internal/daemon/daemonclient")
    reached = []
    for mutation in MUTATIONS:
        if mutation.name not in GO_TEST_CASES:
            continue
        package, selector = GO_TEST_CASES[mutation.name]
        selected = GO_SELECTED_TESTS[mutation.name]
        diagnostic = EXPECTED_FAILURES[mutation.name]
        if "/" in selected:
            parent = selected.split("/", 1)[0]
            go_output = (
                f"=== RUN   {parent}\n=== RUN   {selected}\n"
                f"    {selected}: carried_test.go:7: {diagnostic}\n"
                f"--- FAIL: {parent} (0.00s)\n"
                f"    --- FAIL: {selected} (0.00s)\n"
            )
        else:
            go_output = (
                f"=== RUN   {selected}\n"
                f"    {selected}: carried_test.go:7: {diagnostic}\n"
                f"--- FAIL: {selected} (0.00s)\n"
            )
        invocations = []

        def route_subprocess(command, **kwargs):
            if command[:3] == [sys.executable, "-m", "pytest"]:
                assert command[3:7] == ["-p", "guard_observer", "-q", *selected_nodes(mutation)]
                environment = kwargs["env"]
                assert environment["AIRPLAY_RESOLUTION_GO_PACKAGE"] == package
                assert environment["AIRPLAY_RESOLUTION_GO_CASE"] == selector
                assert environment["AIRPLAY_RESOLUTION_PROOF_ROOT"] == str(proof_root)
                assert environment["AIRPLAY_RESOLUTION_SOURCE_ROOT"] == str(copied_root)
                with monkeypatch.context() as configured:
                    for key, value in environment.items():
                        configured.setenv(key, value)
                    try:
                        carried_target_resolution_traces(proof_root, source_root=copied_root)
                    except AssertionError as error:
                        record = {
                            "nodeid": selected_nodes(mutation)[0], "when": "call",
                            "exception_type": "AssertionError", "assertion_message": str(error),
                            "statement": "assert result.returncode == 0",
                            "path": "tests/backend/carried_target_resolution_proof.py",
                        }
                    else:
                        raise AssertionError("routing control did not reach its selected Go failure")
                Path(environment["GUARD_REPORT_PATH"]).write_text(json.dumps([record]))
                return subprocess.CompletedProcess(command, 1, "selected Go package reached", "")
            invoked_package = Path(kwargs["cwd"]).relative_to(proof_root).as_posix()
            assert invoked_package in packages
            expected_selector = selector if invoked_package == package else "^$"
            assert command == [go, "test", "-count=1", "-v", "-run", expected_selector, "."]
            invocations.append((invoked_package, expected_selector))
            return subprocess.CompletedProcess(
                command, 1 if invoked_package == package else 0,
                go_output if invoked_package == package else "", "",
            )

        with monkeypatch.context() as routed:
            routed.setattr(subprocess, "run", route_subprocess)
            result = run_guard(copied_root, mutation)
        assert result.returncode == 1
        assert invocations == [
            (candidate, selector if candidate == package else "^$")
            for candidate in packages[:packages.index(package) + 1]
        ]
        assert invocations.count((package, selector)) == 1
        reached.append(mutation.name)
        records = json.loads((copied_root / "guard-call-report.json").read_text())
        assert len(records) == 1 and records[0]["nodeid"] == selected_nodes(mutation)[0]
        assert go_behavior_failure_matches(records[0], diagnostic, selected)
    assert len(reached) == len(set(reached)) == 8
    assert set(reached) == set(GO_TEST_CASES)
    assert {path.relative_to(proof_root): path.read_bytes()
            for path in proof_root.rglob("*.go")} == original_sources


def test_every_guard_has_a_green_baseline_named_kill_and_restored_control(tmp_path):
    assert len({mutation.name for mutation in MUTATIONS}) == len(MUTATIONS)
    assert {mutation.name for mutation in MUTATIONS} == set(EXPECTED_FAILURES)
    assert {mutation.name for mutation in MUTATIONS} == set(SCOPES)
    test_go_mutation_package_mapping_is_complete_and_consistent()
    source_root = Path(__file__).resolve().parents[2]
    for mutation in MUTATIONS:
        copied_root = tmp_path / mutation.name
        shutil.copytree(
            source_root, copied_root,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
        )
        try:
            verify_guard(copied_root, mutation, EXPECTED_FAILURES[mutation.name])
        finally:
            shutil.rmtree(copied_root, ignore_errors=True)
```

Every mutation is applied to one complete function scope. Python scopes come from AST function boundaries. Go scopes come from a complete declaration extracted from a pristine 0001–0005 materialized proof tree. The helper requires exactly one anchor within that named scope, preserves valid indentation, parses modified Python, and lets the named Go package test compile the modified declaration. Go mutations never edit a patch file or integration source tree.

`GO_TEST_CASES` binds each of the eight Go mutation names to its exact package directory and anchored `-run` expression. `run_guard` forwards that pair through `AIRPLAY_RESOLUTION_GO_PACKAGE` and `AIRPLAY_RESOLUTION_GO_CASE` to the Task 6 selected package invocation. The successful Go build control also looks up its package in `GO_TEST_CASES`. The inventory check requires the same eight unique mutation names in `MUTATIONS`, `GO_TEST_CASES`, `GO_PROOF_PATHS`, and `GO_SELECTED_TESTS`, checks each proof file's package, and derives each expected anchored selector from its selected test identity. The three completion mutations share the same package and test selector, with a separate mapping for each mutation name.

The read-only routing control calls `run_guard` for all eight Go mappings, routes its child command into the actual `carried_target_resolution_traces` helper, and records the helper's package subprocess calls. It requires the exact mapped package and selector once before evaluating the nested matcher. Preceding packages compile with `-run '^$'`. The selected synthetic failure ends the producer loop at that package. This control leaves every materialized Go source byte unchanged and performs no source mutation or real Go invocation. Its synthetic failure supplies routing evidence. The separate baseline, mutant, and restored runs supply behavioral mutation evidence. The Task 6 assertion separates the package label from Go stdout with a newline so the first `=== RUN` marker remains a complete line.

`guard-call-report.json` is the structured observer artifact. Each call-phase record has `nodeid`, `when`, `exception_type`, `assertion_message`, `statement`, and `path`, where `assertion_message` is the raw `str(call.excinfo.value)` from the selected pytest call. `GO_SELECTED_TESTS` binds each Go mutation to its exact top-level test or parent/subtest name. The matcher requires the parent and selected-child `=== RUN` markers and the selected child's indented `--- FAIL` marker for nested tests. It accepts both the Go 1.14 child-qualified location and the direct `_test.go` location form, with the diagnostic inside the selected child's run/fail block. Top-level Go tests retain their exact one-run/one-failure path. It rejects a parent-only failure and a different child carrying the same diagnostic. The observer regression sends the review's nested Go 1.14 output through real pytest assertion rewriting and structured capture, checks the direct filename form, and retains different-assertion, wrong-subtest, parent-only, build, import, setup, and source-context-only negative controls. `verify_guard` filters records by the exact selected node and `AssertionError`, then matches only the structured `assertion_message`. It never scans the outer pytest output for a Go line.

The sequential source-root control changes only the sentinel declaration in each disposable copy of 0005, preserving its hunk line counts and all four legacy patch inputs. The two sentinels must differ. Each one is checked in the materialized production declaration and read back from that compiled Go sentinel through `SOURCE_ROOT_SENTINEL=` output. Complete the first guard's baseline, mutation, and restored control before deleting its entire source/proof tree. The second materialization deliberately retains the first helper object in `sys.modules` while that object's `__file__` no longer exists. It must read the second explicit source root and produce B's marker. The test clears the two helper-module cache entries before the first import and restores the prior entries in `finally`. Guard subprocesses use fresh interpreters with their copied source root on `PYTHONPATH`. A stale module-relative patch read now fails by deletion or produces the wrong compiled marker, even if a manifest records the requested path. Neither outcome counts as a mutation kill.

| Guard | Materialized mutation | Exact collected node and behavioral assertion |
| --- | --- | --- |
| Reconnect policy | `ReconnectLifecycle._begin_stream`, replace `mirror_video_policy=mirror_policy` with `MirrorVideoPolicy()` | `tests/session/test_reconnect.py::test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts[endpoint-generation]` and `tests/session/test_reconnect.py::test_composed_mirror_reconnect_preserves_cap_with_fresh_attempts[daemon-instance]`, the second call's policy mapping differs |
| Original start attempt and exact acknowledgement | `DoubleTakeTransport._stop_owned`, replace `attempt_id=stream.attempt_id` with `attempt_id=str(context.operation_id)`, or separately change `resolution_failure_ack=True` to `False` | `tests/transport/test_doubletake.py::test_capped_cleanup_uses_original_start_id_not_stop_id` for the attempt ID, or `tests/transport/test_doubletake.py::test_capped_ack_retry_after_lost_reply_preserves_newer_attempt` for the acknowledgement flag, the exact payload assertion fails |
| Credential retry options | `DoubleTakeTransport.submit_credential`, replace the copied maximum expression with `None` | `tests/transport/test_doubletake.py::test_capped_credential_resume_repeats_start_options`, the maximum mapping assertion fails |
| Duplicate JSON keys accepted | `PublishedDoubletakeControl._response_object`, replace `object_pairs_hook=reject_duplicates` with `object_pairs_hook=dict` | `tests/backend/test_control.py::test_resolution_process_response_rejects_duplicate_members[stream-attempt]`, the duplicate response is accepted after its unique control passed |
| Old table or missing base token | `features_from_help`, substitute the volume table for the resolution table, or fabricate `status-source` in the local advertised-token input before all recognition gates | `tests/backend/test_contract.py::test_target_resolution_third_table_and_token_matrix`, the full-token or missing-base assertion fails |
| Missing feature refusal | `PublishedDoubletakeProfile.try_argv`, change the exact `has_resolution_options and not features.target_resolution` condition to `False` | `tests/backend/test_control.py::test_resolution_options_refuse_before_any_io_without_capability`, the no-process-call contract fails with a safe process output fixture |
| Dispatch and ownership fences | `PublishedDoubletakeControl.request`, change the required missing-fence guard to `if False:` in the `authority_fence_bypassed` record. Keep the test's `changed_owner` stage as an independent passing control for the owner-change path, without claiming a second mutation record. | `tests/backend/test_control.py::test_resolution_mutations_preserve_dispatch_and_daemon_authority_fences`, the no-I/O or exact-order assertion fails |
| Actual encoded size | `DoubleTakeTransport._claim_streaming_readiness`, replace `selected_row.video_size` with dimensions from `selected_row.source` | `tests/transport/test_doubletake.py::test_capped_readiness_requires_current_attempt_and_encoded_size`, the 1280x720 encoded-size assertion fails while source size is 1920x1080 |
| Ready handle order | `DoubleTakeTransport._claim_streaming_readiness`, move the ready emission before handle finalization while leaving the later assignment | `tests/transport/test_doubletake.py::test_capped_final_handle_is_identical_in_ready_result_and_cleanup`, `ready.stream == result.value` fails |
| Foreign row used for readiness | `select_target_observation`, replace exact-attempt filtering with all `status.streams` | `tests/transport/test_doubletake.py::test_capped_status_selection_is_target_local`, the start success assertion fails |
| Foreign size rejected before selection | `DoubleTakeTransport._select_readiness_row`, insert a syntactically valid oversize scan of all rows immediately before exact target selection | `tests/transport/test_doubletake.py::test_capped_status_selection_is_target_local`, foreign-only progress incorrectly refuses the valid following requested row |
| Duplicate exact row accepted | `DoubleTakeTransport._select_readiness_row`, change `len(selection.exact_rows) > 1` to `> 2` | `tests/transport/test_doubletake.py::test_capped_duplicate_matching_rows_refuse_among_unrelated_streams`, ready/refusal assertion fails |
| Fit removed from refresh, fallback, or Digest | In the materialized `setupMirrorSession` declaration replace the single fit call with the buildable typed `fitted, err := candidate, error(nil)`. Run each named trace node on its own pristine proof copy. | `tests/backend/test_carried_target_resolution_patch.py::test_refresh_preserves_cap_trace`, `tests/backend/test_carried_target_resolution_patch.py::test_fallback_preserves_cap_trace`, or `tests/backend/test_carried_target_resolution_patch.py::test_digest_preserves_cap_trace`, and the corresponding Go failure string appears |
| Capped group key ignored | Materialized `connectAndStream`, change `existing.key == fittedKey` to codec-only comparison | `tests/backend/test_carried_target_resolution_patch.py::test_changed_fitted_key_refuses_old_group_trace`, `changed_fitted_key_reused` |
| Raw credential status reports success | `MirrorLifecycle._credential_effect`, replace the raw streaming observation statement with itself plus a direct `_credential_report(ctx, settlement, report='connected')` call on the same line | `tests/session/test_lifecycle_regressions.py::test_capped_credential_connected_waits_for_verified_ready`, pending report is no longer `None` |
| Completion not retained | Materialized `handleDisconnect`, replace `d.resolutionCompleted[key] = completion` with `if false { d.resolutionCompleted[key] = completion }` | `tests/backend/test_carried_target_resolution_patch.py::test_lost_reply_newer_attempt_trace`, `completion_evidence_missing` |
| New attempt evicts A completion | Materialized `handleConnect`, insert a target-scoped loop deleting completed keys for that target before `connectKey` | `tests/backend/test_carried_target_resolution_patch.py::test_lost_reply_newer_attempt_trace`, `completion_evidence_missing` |
| Active B checked before completed A | Materialized `handleDisconnect`, add `&& d.streams[target] == nil` to the exact blank-identifier completion lookup | `tests/backend/test_carried_target_resolution_patch.py::test_lost_reply_newer_attempt_trace`, `completed_attempt_checked_after_active_target` |
| Unknown C borrows completion | Materialized `handleDisconnect`, change the no-known-pair return from `DisconnectAttemptMismatch` to `DisconnectAlreadyRetired` | `tests/backend/test_carried_target_resolution_patch.py::test_unknown_attempt_mismatch_trace`, `unknown_attempt_not_mismatch` |
| Target-wide absence required | `DoubleTakeTransport._stop_owned`, add an async status-row-presence condition to the exact successful-outcome check | `tests/transport/test_doubletake.py::test_capped_cleanup_accepts_exact_receipt_with_newer_target_row`, exact A receipt is rejected while B remains active |
| Transient telemetry serialized | `encode_session`, pass `_SESSION_FIELDS + (("mirror_video_size", _SIZE_OR_NONE),)` to `_fields_of` | `tests/storage/test_atomic_records.py::test_mirror_telemetry_does_not_change_session_wire_bytes`, the telemetry and no-telemetry documents differ |
| Mirror size used as Virtual choice | `Presenter._resolution_choices`, insert `snapshot.mirror_video_size` into its candidate list | `tests/ui/test_presenter.py::test_mirror_telemetry_never_becomes_virtual_resolution_candidate`, the identical-state candidate tuples differ |

The harness verifies `set(SCOPES) == {mutation.name for mutation in MUTATIONS}` and the same equality for `EXPECTED_FAILURES`. It runs collection with the explicit concrete node IDs. For the reconnect parameterization, `CONCRETE_NODE_IDS` contains exactly `[endpoint-generation]` and `[daemon-instance]`, and collection output must equal those two IDs. No unsuffixed function name is treated as a collected test.

For each mutation, extract exactly one Python AST function or complete materialized Go declaration, then require `scope.count(old) == 1`. Python replacements retain correct relative block indentation and must pass `ast.parse`. Go replacements operate only on `materialize_carried_resolution_proof` output and the corresponding `test_carried_target_resolution_patch.py` node runs `go test` against that exact proof root through `AIRPLAY_RESOLUTION_PROOF_ROOT`. Typed Go mutants use `error(nil)`, preserve Go block syntax, and must pass compilation before the named behavior assertion is accepted. A probe setup mismatch, collection error, compile error, missing tool, or unrelated test failure cannot count as a kill.

Each copied worktree gets an independent pristine baseline, one scoped mutation, one exact node selection, and one restored control. Restore original bytes in `finally`, verify the exact named behavioral failure text, then rerun the baseline green. Go mutants change only files beneath the copied worktree's disposable `.resolution-proof` directory. The approved integration source and vendor patch files remain untouched.

### Step 2: Run mutation controls and repair any weak probe


```bash
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
"$PYTHON" -m pytest -q tests/acceptance/test_mirror_target_resolution_mutations.py tests/backend/test_carried_source_patch.py -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t14-mutation-XXXXXX)"
```

For every mutation, record the baseline exit, mutant exit, exact behavioral failure line, and restored-control exit in the test output or report. If a mutant passes, strengthen the named test or split the mutation until the test observes the mechanism directly. Do not claim a tool failure as a kill.

### Step 3: Run the complete offline suite and final artifact checks

```bash
export QT_QPA_PLATFORM=offscreen
unset AIRPLAY_LINUX_LIVE_BACKEND AIRPLAY_LINUX_LIVE_KDE AIRPLAY_LINUX_LIVE_HARDWARE
export CGO_ENABLED=0 GOPROXY=off GOSUMDB=off GOTOOLCHAIN=local GOWORK=off GOFLAGS=
PYTHON=/data/home/henry-arch/.venvs/airplay-linux/bin/python
command -v git
command -v go
"$PYTHON" --version
go version
"$PYTHON" -m pytest -q -m 'not live_backend and not live_kde and not live_hardware' --basetemp="$(mktemp -d /tmp/ap-res-t14-all-XXXXXX)"
git diff --check
sha256sum vendor/doubletake/0001-capture-report-selected-source.patch vendor/doubletake/0002-status-report-selected-source.patch vendor/doubletake/0003-capability-tokens.patch vendor/doubletake/0004-target-volume.patch vendor/doubletake/0005-target-resolution.patch
```

Run native `go test -count=1 ./...`, `go vet ./...`, and `go build ./...` only in an isolated local build environment with cached dependencies and network fetching disabled. Record unavailable native prerequisites separately. The standard-library-only producer proof remains mandatory.

### Step 4: Perform the plan grammar self-check without PM validation

Use the installed grammar and parser source only to confirm that every task body and title survived. Check that there is one `## Global Constraints` section before Task 1, exactly fourteen canonical `## Task N:` headings, exactly one TitleCase implementer tier per task, no unsupported H2 headings inside task bodies, and no task-number gaps. Do not run `sdd-state validate-plan` in this PM planning phase. PM runs that command after the independent reviewer approves the exact uncommitted bytes.

### Step 5: Commit implementation verification assets

```bash
git add tests/acceptance/test_mirror_target_resolution_mutations.py tests/backend/test_carried_source_patch.py tests/session/test_reconnect.py tests/transport/test_doubletake.py tests/backend/test_contract.py tests/backend/test_control.py tests/backend/test_carried_target_resolution_patch.py tests/session/test_lifecycle_regressions.py tests/storage/test_atomic_records.py tests/ui/test_presenter.py
git commit -m "test: mutation-probe mirror target resolution guards"
```
