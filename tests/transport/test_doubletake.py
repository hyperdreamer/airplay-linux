"""Exact target/daemon admission and per-stream transport, without live I/O."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from dataclasses import replace
from uuid import UUID

import pytest

from airplay_linux.backend.contract import (
    AckReply, BackendSource, BackendStream, CredentialSubmissionReply, DisconnectReply,
    ResolutionFailure, StatusReply, decode_status,
)
from airplay_linux.capture.source import (
    SourceRefusal, SourceVerificationRefusal, verify_reported_source,
)
from airplay_linux.display.inventory import KScreenInventory, KScreenReportedSourceVerifier
from airplay_linux.backend.control import (
    ApplicationContractProfile, BackendNotice, BackendNoticeKind, BackendOperation,
    ConnectPayload, DisconnectPayload, EmptyPayload, ProfileCommand,
    PublishedDoubletakeControl, PublishedDoubletakeProfile,
)
from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.messages import (
    CredentialRequestPayload, MutePayload, RetryCleanup, SourceVerificationPayload,
    Start, Stop, TransportEventKind,
)
from airplay_linux.domain.relay import PendingStartCleanupOwner, Submitted
from airplay_linux.domain.operations import InstanceId, OperationId, ProcessIdentity, SensitiveText
from airplay_linux.domain.ports import CommandOutput
from airplay_linux.domain.records import AudioStartReceipt, DaemonRecord, OriginalDaemonIdentity
from airplay_linux.domain.resources import (
    AudioPolicy, AudioState, Err, ErrorCode, MirrorVideoPolicy, Mode, Ok,
    PhysicalMonitorSource, Size, StartRequest, TransportState, VolumeLevel,
)
from airplay_linux.session.engine import SessionManager
from airplay_linux.session.mirror import build_lifecycle_handlers
from airplay_linux.session.reconnect import DaemonRecovery
from airplay_linux.session.testing import SessionRig
from airplay_linux.storage import AtomicFiles, JsonReceiverStore
from airplay_linux.testing.adapters import Deferred, FakeCapture, Journal, SequenceIds
from airplay_linux.testing.builders import context, physical, target, virtual_handle
from airplay_linux.testing.time import FakeClock, FakeScheduler
from airplay_linux.transport.doubletake import (
    CONNECT_STREAMING_TIMEOUT, PERMISSION_WAIT_TIMEOUT, SOURCE_POLL_INTERVAL,
    SOURCE_TIMEOUT, STATUS_FAILURE_BUDGET, DoubleTakeTransport,
)
from airplay_linux.transport.targets import TargetRegistry
from airplay_linux.trust.fences import TrustFence, TrustFenceRegistry
from airplay_linux.trust.keyring import BackendKeyringStore
from airplay_linux.process.daemon_registry import DaemonNotice


class Subscription:
    def __init__(self, callbacks, callback):
        self.callbacks, self.callback = callbacks, callback

    def close(self):
        if self.callback in self.callbacks:
            self.callbacks.remove(self.callback)


class Gate:
    def __init__(self):
        self.entered = asyncio.Event()
        self.result = Deferred()

    async def wait(self):
        self.entered.set()
        return await self.result.wait()

    def release(self, value=None):
        self.result.resolve(value)


def daemon(number=9):
    return DaemonRecord(
        schema_version=1, instance_uuid=InstanceId(UUID(int=number)),
        owner_token="private-owner-canary", app=ProcessIdentity(pid=100, start_ticks=1),
        supervisor=ProcessIdentity(pid=200 + number, start_ticks=2),
        daemon=ProcessIdentity(pid=300 + number, start_ticks=3), protocol_version="v1",
        socket_path=f"/run/private/{number}/daemon.sock", lifecycle="running",
        runtime_directory=f"/run/private/{number}",
    )


class Registry:
    """Replace only process ownership admission; transport keeps real fencing."""

    def __init__(self):
        self.record = daemon()
        self.callbacks = []
        self.gate = None
        self.ensure_calls = 0
        self.restart_calls = 0
        self.shutdown_result = Ok(value=None)
        self.shutdown_gate = None
        self.shutdown_calls = 0

    def subscribe(self, callback):
        self.callbacks.append(callback)
        return Subscription(self.callbacks, callback)

    def emit(self, kind, instance=None):
        notice = DaemonNotice(kind=kind, instance_uuid=instance or self.record.instance_uuid)
        for callback in tuple(self.callbacks):
            callback(notice)

    async def ensure(self):
        self.ensure_calls += 1
        if self.gate is not None:
            gate, self.gate = self.gate, None
            await gate.wait()
        return Ok(value=self.record)

    async def restart(self):
        self.restart_calls += 1
        raise AssertionError("transport must never own restart scheduling")

    async def shutdown(self):
        self.shutdown_calls += 1
        if self.shutdown_gate is not None:
            await self.shutdown_gate.wait()
        return self.shutdown_result


class Control:
    """A typed backend boundary with target-local replies and suspension seams."""

    def __init__(self, record):
        self.record = record
        self.callbacks = []
        self.journal = Journal()
        self.gates = {}
        self.results = defaultdict(deque)
        self.connected = set()
        self.active_attempts: dict[str, str] = {}
        self.video_sizes: dict[str, Size] = {}
        self.targets = {}
        self.audio = set()
        self.muted = {}
        self.closed = False
        self.handshake_gate = None
        self.handshake_wrong = False

    def subscribe(self, callback):
        self.callbacks.append(callback)
        return Subscription(self.callbacks, callback)

    def emit(self, notice):
        for callback in tuple(self.callbacks):
            callback(notice)

    async def handshake(self, owner_token, instance_uuid):
        from airplay_linux.backend.control import Handshake
        if self.handshake_gate is not None:
            await self.handshake_gate.wait()
        return Ok(value=Handshake(
            instance_uuid=InstanceId(UUID(int=999)) if self.handshake_wrong else instance_uuid,
            owner_token=owner_token, daemon=self.record.daemon, protocol_version="v1",
        ))

    async def request(self, operation, receiver, payload, ctx, *, dispatch_fence=None):
        # Mirror the published adapter: a target-addressed state change is never
        # dispatched unfenced, and the fence is evaluated before any effect.
        if dispatch_fence is not None:
            fenced = dispatch_fence()
            if isinstance(fenced, Err):
                return fenced
        self.journal.record("request", operation=operation, target=receiver, payload=payload, context=ctx)
        key = (operation, receiver.receiver_id if receiver is not None else None)
        gate = self.gates.pop(key, None)
        if gate is not None:
            result = await gate.wait()
            if result is not None:
                if isinstance(result, BaseException):
                    raise result
                self.apply_scripted_resolution_effect(operation, receiver, payload, result)
                return result
        queued = self.results[operation]
        if queued:
            result = queued.popleft()
            if isinstance(result, BaseException):
                raise result
            self.apply_scripted_resolution_effect(operation, receiver, payload, result)
            return result
        if operation is BackendOperation.status:
            if self.connected:
                streams = tuple(
                    BackendStream(
                        device="Receiver", target=self.targets[receiver_id], state="streaming",
                        has_audio=False, audio_muted=False,
                        attempt_id=self.active_attempts.get(self.targets[receiver_id]),
                        video_size=self.video_sizes.get(self.targets[receiver_id]),
                    )
                    for receiver_id in self.connected
                )
                return Ok(value=StatusReply(
                    state="streaming", device=None, target=None, has_audio=False,
                    audio_muted=False, needs_credential=False, credential_kind=None,
                    streams=streams,
                ))
            return Ok(value=StatusReply(
                state="idle", device=None, target=None, has_audio=False,
                audio_muted=False, needs_credential=False, credential_kind=None,
                streams=(),
            ))
        if operation is BackendOperation.begin_pairing:
            return Ok(value=StatusReply(
                state="pin_required", device="Receiver", target=receiver.canonical_host,
                has_audio=False, audio_muted=False, needs_credential=True,
                credential_kind="pin", streams=(),
            ))
        if operation is BackendOperation.connect:
            # The adjudicated payload works even with the published CLI profile.
            profile_kwargs = {"features": self.profile_features} if hasattr(self, "profile_features") else {}
            argv = PublishedDoubletakeProfile(socket_path=self.record.socket_path, **profile_kwargs).try_argv(
                operation, receiver, payload,
            )
            assert isinstance(argv, Ok), argv
            self.connected.add(receiver.receiver_id)
            self.targets[receiver.receiver_id] = receiver.canonical_host
            if payload.max_resolution is not None:
                self.active_attempts[receiver.canonical_host] = payload.attempt_id
                self.video_sizes[receiver.canonical_host] = Size(
                    width=min(1280, payload.max_resolution.width),
                    height=min(720, payload.max_resolution.height),
                )
        if operation is BackendOperation.disconnect and isinstance(payload, DisconnectPayload):
            if self.active_attempts.get(receiver.canonical_host) != payload.attempt_id:
                return Err(error=diagnostic(ErrorCode.cleanup_timeout))
            del self.active_attempts[receiver.canonical_host]
            self.video_sizes.pop(receiver.canonical_host, None)
            self.connected.discard(receiver.receiver_id)
            self.audio.discard(receiver.receiver_id)
            return Ok(value=DisconnectReply(
                target=receiver.canonical_host, attempt_id=payload.attempt_id,
                outcome="active_stopped",
            ))
        if operation is BackendOperation.disconnect:
            self.connected.discard(receiver.receiver_id)
            self.audio.discard(receiver.receiver_id)
        if operation is BackendOperation.start_audio:
            self.audio.add(receiver.receiver_id)
        if operation in (BackendOperation.mute, BackendOperation.unmute):
            self.muted[receiver.receiver_id] = operation is BackendOperation.mute
        return Ok(value=AckReply(
            operation=operation.value, target=receiver.canonical_host if receiver else None,
            state="streaming" if operation is BackendOperation.connect else None,
            muted=(operation is BackendOperation.mute) if operation in (
                BackendOperation.mute, BackendOperation.unmute,
            ) else None,
        ))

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

    async def close(self):
        self.closed = True

    def calls(self, operation):
        return [call for call in self.journal.calls("request") if call["operation"] is operation]


class SourceVerifier:
    def __init__(self, result=Ok(value=None)):
        self.calls = []
        self.result = result

    async def verify(self, requested, reported):
        self.calls.append((requested, reported))
        if reported is None or reported.has_position is not True:
            return verify_reported_source(requested, reported, ())
        return self.result


class Harness:
    def __init__(self, tmp_path, source_verifier=None, **features):
        self.features = replace(ApplicationContractProfile(socket_path="/run/private/daemon.sock").features, **features)
        self.registry = Registry()
        self.controls = {}
        self.control = self.factory(self.registry.record)
        self.capture = FakeCapture()
        self.source = physical()
        self.capture.add_physical(self.source)
        self.clock = FakeClock(20)
        self.scheduler = FakeScheduler(self.clock)
        self.fences = TrustFenceRegistry()
        self.credentials = BackendKeyringStore(self.control, self.features)
        self.receivers = JsonReceiverStore(AtomicFiles(root=tmp_path))
        self.transport = DoubleTakeTransport(
            self.factory, self.registry, self.capture, self.credentials, self.receivers,
            self.fences, self.features, self.clock, self.scheduler, SequenceIds(100),
            source_verifier=source_verifier,
        )
        self.a = target()
        self.b = target("b", address="192.0.2.11")
        self.events = []
        self.subscription = self.transport.subscribe(self.events.append)
        self.admit(self.a)
        self.admit(self.b)

    def factory(self, record):
        control = self.controls.setdefault(record.instance_uuid, Control(record))
        control.profile_features = self.features
        return control

    def admit(self, receiver, ctx=None):
        ctx = ctx or context()
        self.fences.set(TrustFence(
            receiver_id=receiver.receiver_id, endpoint_fingerprint=receiver.endpoint_fingerprint,
            endpoint_generation=receiver.endpoint_generation, session_generation=ctx.session_generation,
            trust_generation=ctx.trust_generation or 0,
        ))
        self.transport.update_target(receiver, receiver.receiver_id)

    async def start(self, receiver=None, source=None, ctx=None, enabled=True, **kwargs):
        return await self.transport.start_stream(
            receiver or self.a, source or self.source, AudioPolicy(enabled=enabled), ctx or context(), **kwargs,
        )

    async def handle(self, receiver=None, **kwargs):
        result = await self.start(receiver, **kwargs)
        assert isinstance(result, Ok), result
        return result.value


def resolution_harness(tmp_path, *, source_verifier=None):
    features = {"target_resolution": True}
    if source_verifier is not None:
        features.update(source_reporting=True, source_reporting_complete=True)
    h = Harness(tmp_path, source_verifier=source_verifier, **features)
    h.control.profile_features = h.features
    return h


def resolution_status(
    receiver, state, attempt_id, *, video_width=None, video_height=None, source=None,
) -> StatusReply:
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


def _source_status(receiver, source, state="streaming", *, needs_credential=False):
    stream = {
        "device": "Receiver", "device_ip": receiver.canonical_host,
        "state": state, "has_audio": False, "audio_muted": False,
    }
    if needs_credential:
        stream["credential_kind"] = "pin"
    if source is not None:
        stream["source"] = {
            "type": source.type, "width": source.width, "height": source.height,
            "has_position": source.has_position,
        }
        if source.x is not None and source.y is not None:
            stream["source"].update(x=source.x, y=source.y)
    decoded = decode_status({
        "ok": True, "state": state, "has_audio": False,
        "audio_muted": False, "device": None if state == "connecting" else "Receiver",
        "device_ip": None if state == "connecting" else receiver.canonical_host,
        "streams": [stream],
    })
    assert isinstance(decoded, StatusReply), decoded
    return Ok(value=decoded)


class _KScreenProcess:
    def __init__(self, document):
        self.document = document

    async def run(self, spec, timeout, stdin=None):
        return Ok(value=CommandOutput(
            exit_code=0, stdout=json.dumps(self.document).encode(), stderr=b"",
        ))


def _pin_required_status(receiver):
    decoded = decode_status({
        "ok": True, "state": "pin_required", "has_audio": False, "audio_muted": False,
        "device": "Receiver", "device_ip": receiver.canonical_host,
        "needs_credential": True, "needs_pin": True, "credential_kind": "pin",
        "streams": [{
            "device": "Receiver", "device_ip": receiver.canonical_host,
            "state": "pin_required", "has_audio": False, "audio_muted": False,
            "credential_kind": "pin",
        }],
    })
    assert isinstance(decoded, StatusReply), decoded
    return Ok(value=decoded)


def _original_daemon(record, *, socket_path=None):
    return OriginalDaemonIdentity(
        launch_uuid=UUID(int=88),
        instance_uuid=record.instance_uuid,
        endpoint_generation=1,
        daemon_process=record.daemon,
        runtime_directory=record.runtime_directory,
        socket_path=record.socket_path if socket_path is None else socket_path,
    )


def _production_source_verifier(*, unknown_enabled_output=False):
    outputs = [{
        "id": 1, "name": "DP-1", "enabled": True, "connected": True,
        "type": 14, "pos": {"x": 0, "y": 0},
        "size": {"width": 1920, "height": 1080}, "scale": 1,
    }]
    if unknown_enabled_output:
        outputs.append({
            "id": 2, "name": "HDMI-1", "connected": True,
            "type": 6, "pos": {"x": 0, "y": 0},
            "size": {"width": 1920, "height": 1080}, "scale": 1,
        })
    return KScreenReportedSourceVerifier(
        KScreenInventory(_KScreenProcess({"outputs": outputs})),
        physical_inventory_available=True,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reported", "reason", "unknown_enabled_output"),
    [
        (None, SourceRefusal.MISSING_SOURCE, False),
        (
            BackendSource(
                type=1, width=1920, height=1080, x=None, y=None, has_position=False,
            ),
            SourceRefusal.MISSING_POSITION, False,
        ),
        (
            BackendSource(type=1, width=1920, height=1080, x=0, y=0),
            SourceRefusal.UNREADABLE_LAYOUT, True,
        ),
    ],
)
async def test_typed_source_refusals_reach_transport_diagnostic(
    tmp_path, reported, reason, unknown_enabled_output,
):
    verifier = _production_source_verifier(unknown_enabled_output=unknown_enabled_output)
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))
    pending = asyncio.create_task(h.start())
    await _drain_transport()
    if reason is SourceRefusal.MISSING_SOURCE:
        assert not pending.done()
        h.scheduler.advance(5.0)
        await _drain_transport()
    result = await pending

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.unsupported_source
    assert result.error.detail == reason.value
    assert verifier.last_observation is not None
    assert verifier.last_observation.reason is reason
    failures = [event for event in h.events if event.kind is TransportEventKind.failed]
    assert failures and failures[-1].payload.diagnostic.detail == reason.value
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1


@pytest.mark.asyncio
async def test_verified_source_geometry_is_observable_on_ready_event(tmp_path):
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    reported = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))

    result = await h.start()

    assert isinstance(result, Ok), result
    assert result.value.source_connector == "DP-1"
    ready = next(event for event in h.events if event.kind is TransportEventKind.ready)
    assert isinstance(ready.payload, SourceVerificationPayload)
    assert ready.payload.connector == "DP-1"
    assert (ready.payload.source_type, ready.payload.width, ready.payload.height) == (1, 1920, 1080)
    assert (ready.payload.x, ready.payload.y) == (0, 0)
    assert not hasattr(ready.payload, "token")
    assert not hasattr(ready.payload, "socket_path")


async def _drain_transport():
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("incomplete", ["other_target", "absent_source", "duplicate_target", "wrong_reply", "read_error"])
async def test_reported_source_waits_for_exact_target_evidence(tmp_path, incomplete):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    observations = {
        "other_target": _source_status(h.b, source),
        "absent_source": _source_status(h.a, None),
        "duplicate_target": Ok(value=replace(
            _source_status(h.a, source).value,
            streams=_source_status(h.a, source).value.streams * 2,
        )),
        "wrong_reply": Ok(value=AckReply(operation="status")),
        "read_error": Err(error=diagnostic(ErrorCode.transport_failed)),
    }
    h.control.results[BackendOperation.status].extend([
        observations[incomplete], _source_status(h.a, source),
    ])

    pending = asyncio.create_task(h.start())
    await _drain_transport()
    assert len(h.control.calls(BackendOperation.status)) == 1
    assert not pending.done()
    expected_before_retry = [("DP-1", None)] if incomplete == "absent_source" else []
    assert verifier.calls == expected_before_retry
    assert not any(event.kind is TransportEventKind.ready for event in h.events)

    h.scheduler.advance(0.099)
    await _drain_transport()
    assert len(h.control.calls(BackendOperation.status)) == 1
    h.scheduler.advance(0.001)
    result = await pending

    assert isinstance(result, Ok), result
    assert len(h.control.calls(BackendOperation.status)) == 2
    expected_calls = [("DP-1", source)]
    if incomplete == "absent_source":
        expected_calls.insert(0, ("DP-1", None))
    assert verifier.calls == expected_calls
    assert any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
async def test_reported_source_credential_challenge(tmp_path):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    stream = BackendStream(
        device="Receiver", target=h.a.canonical_host, state="pin_required",
        has_audio=False, audio_muted=False, source=None,
    )
    h.control.results[BackendOperation.status].append(Ok(value=StatusReply(
        state="pin_required", device="Receiver", target=h.a.canonical_host,
        has_audio=False, audio_muted=False, needs_credential=True,
        credential_kind="pin", streams=(stream,),
    )))

    result = await h.start()

    assert_error(result, ErrorCode.dependency_incompatible)
    assert verifier.calls == []
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.control.calls(BackendOperation.disconnect)[0]["target"]["receiver_id"] == h.a.receiver_id
    assert h.transport._streams == {}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
async def test_reported_source_foreign_credential_challenge(tmp_path):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    requested = _source_status(h.a, source).value
    foreign = replace(
        requested.streams[0], target=h.b.canonical_host,
        state="pin_required", credential_kind="pin",
    )
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        requested, state="pin_required", target=h.b.canonical_host,
        needs_credential=True, credential_kind="pin",
        streams=(foreign, *requested.streams),
    )))

    result = await h.start()

    assert isinstance(result, Ok), result
    assert verifier.calls == [("DP-1", source)]
    assert h.control.calls(BackendOperation.disconnect) == []
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("credential_kind", ["pin", "password"])
@pytest.mark.parametrize("projected_target", ["requested", "other"])
@pytest.mark.parametrize("cleanup", ["confirmed", "rejected", "timeout"])
async def test_reported_source_credential_challenge_refuses_complete_geometry(
    tmp_path, credential_kind, projected_target, cleanup,
):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_source_status(h.b, source))
    b = await h.handle(h.b, ctx=context(lease=2))
    h.events.clear()
    verifier.calls.clear()

    reported = _source_status(h.a, source).value
    waiting = replace(
        reported.streams[0], state="pin_required", credential_kind=credential_kind,
    )
    challenge = replace(
        reported, state="pin_required", needs_credential=True,
        credential_kind=credential_kind, streams=(waiting,),
    )
    if projected_target == "other":
        challenge = replace(
            challenge, target=h.b.canonical_host,
            streams=(replace(waiting, target=h.b.canonical_host), waiting),
        )
    h.control.results[BackendOperation.status].extend([
        _source_status(h.a, None), Ok(value=challenge),
    ])
    if cleanup == "rejected":
        h.control.results[BackendOperation.disconnect].append(
            Err(error=diagnostic(ErrorCode.transport_failed)),
        )
    elif cleanup == "timeout":
        disconnect = h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = Gate()

    pending = asyncio.create_task(h.start())
    await _drain_transport()
    assert not pending.done()
    h.scheduler.advance(0.1)
    await _drain_transport()

    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert verifier.calls == [("DP-1", None)]
    if cleanup == "timeout":
        assert disconnect.entered.is_set()
        assert not pending.done()
        h.scheduler.advance(5.0)
        await _drain_transport()
    assert pending.done()
    assert_error(
        await pending,
        ErrorCode.dependency_incompatible if cleanup == "confirmed" else ErrorCode.cleanup_timeout,
    )
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == 1
    assert calls[0]["target"]["receiver_id"] == h.a.receiver_id
    assert h.b.receiver_id in h.control.connected
    assert h.transport._streams[b.lease_id].handle == b
    assert (context().transport_lease_id in h.transport._streams) is (cleanup != "confirmed")
    assert {call["operation"] for call in h.control.journal.calls("request")} == {
        BackendOperation.connect, BackendOperation.status, BackendOperation.disconnect,
    }
    assert h.scheduler.pending() == ()
    if cleanup == "timeout":
        disconnect.release()
        await _drain_transport()
        assert h.control.connected == {h.b.receiver_id}
        assert context().transport_lease_id not in h.transport._streams


@pytest.mark.asyncio
@pytest.mark.parametrize("credential_kind", ["pin", "password"])
async def test_reported_source_foreign_credential_challenge_does_not_refuse_requested_stream(
    tmp_path, credential_kind,
):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    reported = _source_status(h.a, source).value
    foreign = replace(
        reported.streams[0], target=h.b.canonical_host,
        state="pin_required", credential_kind=credential_kind,
    )
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        reported, state="pin_required", target=h.b.canonical_host,
        needs_credential=True, credential_kind=credential_kind,
        streams=(foreign, *reported.streams),
    )))

    result = await h.start()

    assert isinstance(result, Ok), result
    assert verifier.calls == [("DP-1", source)]
    assert any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.control.calls(BackendOperation.disconnect) == []
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("final_observation", ["source", "challenge"])
async def test_source_and_challenge_share_one_post_connect_deadline(tmp_path, final_observation):
    verifier = SourceVerifier()
    h = Harness(tmp_path, source_verifier=verifier, physical_source=True, source_reporting_complete=True)
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    foreign = _source_status(h.b, source).value
    foreign_challenge = Ok(value=replace(
        foreign, state="pin_required", needs_credential=True, credential_kind="pin",
        streams=(replace(foreign.streams[0], state="pin_required", credential_kind="pin"),),
    ))
    # Alternate incomplete requested evidence and another target's challenge.
    # Neither observation establishes readiness or replenishes the original budget.
    h.control.results[BackendOperation.status].extend(
        _source_status(h.a, None) if index % 2 == 0 else foreign_challenge
        for index in range(49)
    )
    pending = asyncio.create_task(h.start())
    await _drain_transport()
    for _ in range(48):
        h.scheduler.advance(0.1)
        await _drain_transport()
    assert len(h.control.calls(BackendOperation.status)) == 49
    late = h.control.gates[(BackendOperation.status, None)] = Gate()
    h.scheduler.advance(0.1)
    await _drain_transport()
    assert late.entered.is_set() and not pending.done()
    final = _source_status(h.a, source)
    if final_observation == "challenge":
        report = final.value
        final = Ok(value=replace(
            report, state="pin_required", needs_credential=True, credential_kind="pin",
            streams=(replace(report.streams[0], state="pin_required", credential_kind="pin"),),
        ))
    # Let a reply return at the absolute deadline before delivering timer callbacks.
    h.clock.advance(0.1)
    late.release(final)
    await _drain_transport()
    assert pending.done(), "alternating source/challenge observations reset the shared deadline"
    assert_error(await pending, ErrorCode.unsupported_source)
    assert len(h.control.calls(BackendOperation.status)) == 50
    assert len(verifier.calls) == 25
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.transport._streams == {}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["source", "ack_challenge", "status_challenge"])
@pytest.mark.parametrize("cleanup", ["rejected", "timeout"])
async def test_unconfirmed_start_disconnect_takes_cleanup_timeout_precedence(tmp_path, failure, cleanup):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier, physical_source=True, source_reporting_complete=True,
        owned_daemon_control=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_source_status(h.b, source))
    b = await h.handle(h.b, ctx=context(lease=2))
    h.events.clear()
    verifier.calls.clear()
    verifier.result = Err(error=diagnostic(ErrorCode.unsupported_source)) if failure == "source" else Ok(value=None)
    if failure == "ack_challenge":
        h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
            operation="connect", target=h.a.canonical_host, state="pin_required",
        )))
    else:
        report = _source_status(h.a, source).value
        if failure == "status_challenge":
            report = replace(
                report, state="pin_required", needs_credential=True, credential_kind="pin",
                streams=(replace(report.streams[0], state="pin_required", credential_kind="pin"),),
            )
        h.control.results[BackendOperation.status].append(Ok(value=report))
    h.control.connected.add(h.a.receiver_id)
    if cleanup == "rejected":
        h.control.results[BackendOperation.disconnect].append(Err(error=diagnostic(ErrorCode.transport_failed)))
    else:
        gate = h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.start())
    await _drain_transport()
    if failure == "ack_challenge":
        h.scheduler.advance(CONNECT_STREAMING_TIMEOUT)
        await _drain_transport()
    if cleanup == "timeout":
        assert gate.entered.is_set() and not pending.done()
        h.scheduler.advance(5.0)
        await _drain_transport()
    assert pending.done()
    assert_error(await pending, ErrorCode.cleanup_timeout)
    assert context().transport_lease_id in h.transport._streams
    assert h.transport._streams[b.lease_id].handle == b
    assert h.b.receiver_id in h.control.connected
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.control.calls(BackendOperation.disconnect)[0]["target"]["receiver_id"] == h.a.receiver_id
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert {call["operation"] for call in h.control.journal.calls("request")} <= {
        BackendOperation.connect, BackendOperation.status, BackendOperation.disconnect,
    }
    if cleanup == "timeout":
        gate.release()
        await _drain_transport()
        assert context().transport_lease_id not in h.transport._streams
        assert h.control.connected == {h.b.receiver_id}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
async def test_reported_source_wait_has_one_five_second_deadline(tmp_path):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].extend(
        _source_status(h.b, source) if index % 2 else _source_status(h.a, None)
        for index in range(60)
    )

    pending = asyncio.create_task(h.start())
    await _drain_transport()
    assert len(h.control.calls(BackendOperation.status)) == 1
    assert not pending.done()

    for _ in range(49):
        h.scheduler.advance(0.1)
        await _drain_transport()
    assert len(h.control.calls(BackendOperation.status)) == 50
    assert not pending.done()

    h.scheduler.advance(0.1)
    await _drain_transport()
    assert pending.done()
    result = await pending

    assert_error(result, ErrorCode.unsupported_source)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert len(h.control.calls(BackendOperation.status)) == 50
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.transport._streams == {}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["status", "verifier"])
@pytest.mark.parametrize("expiry", ["scheduler", "late_reply"])
async def test_reported_source_deadline_bounds_inflight_observation(tmp_path, blocked, expiry):
    gate = Gate()

    class WaitingVerifier(SourceVerifier):
        async def verify(self, requested, reported):
            await gate.wait()
            return await super().verify(requested, reported)

    verifier = WaitingVerifier() if blocked == "verifier" else SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    if blocked == "status":
        h.control.gates[(BackendOperation.status, None)] = gate
    else:
        h.control.results[BackendOperation.status].append(_source_status(
            h.a, BackendSource(type=1, width=1920, height=1080, x=0, y=0),
        ))
    pending = asyncio.create_task(h.start())
    await gate.entered.wait()
    h.scheduler.advance(4.9)
    await _drain_transport()
    assert not pending.done()
    if expiry == "scheduler":
        h.scheduler.advance(0.1)
    else:
        h.clock.advance(0.1)
        gate.release(_source_status(
            h.a, BackendSource(type=1, width=1920, height=1080, x=0, y=0),
        ))
    await _drain_transport()
    assert pending.done()

    assert_error(await pending, ErrorCode.unsupported_source)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.transport._streams == {}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
async def test_reported_source_deadline_starts_after_connect_acknowledgement(tmp_path):
    h = Harness(
        tmp_path, source_verifier=SourceVerifier(),
        physical_source=True, source_reporting_complete=True,
    )
    connect = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    status = h.control.gates[(BackendOperation.status, None)] = Gate()
    pending = asyncio.create_task(h.start())
    await connect.entered.wait()
    h.scheduler.advance(4.0)
    connect.release()
    await status.entered.wait()

    h.scheduler.advance(4.9)
    await _drain_transport()
    assert not pending.done()
    h.scheduler.advance(0.1)
    await _drain_transport()
    assert pending.done()

    assert_error(await pending, ErrorCode.unsupported_source)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


@pytest.mark.asyncio
async def test_reported_source_deadline_does_not_reset_after_incomplete_reads(tmp_path):
    verified = Gate()

    class WaitingVerifier(SourceVerifier):
        async def verify(self, requested, reported):
            await verified.wait()
            return await super().verify(requested, reported)

    h = Harness(
        tmp_path, source_verifier=WaitingVerifier(),
        physical_source=True, source_reporting_complete=True,
    )
    h.control.results[BackendOperation.status].extend([
        Ok(value=AckReply(operation="status")), _source_status(h.b, None),
        _source_status(h.a, BackendSource(type=1, width=1920, height=1080, x=0, y=0)),
    ])
    pending = asyncio.create_task(h.start())
    await _drain_transport()
    h.scheduler.advance(0.1)
    await _drain_transport()
    h.scheduler.advance(0.1)
    await verified.entered.wait()

    # A completion at the original deadline is too late even if its timeout
    # callback has not run yet; the two reads must not replenish the budget.
    h.clock.advance(4.8)
    verified.release()
    assert_error(await pending, ErrorCode.unsupported_source)
    assert len(h.control.calls(BackendOperation.status)) == 3
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
async def test_reported_source_wall_deadline_does_not_restart_after_a_read(tmp_path, monkeypatch):
    loop = asyncio.get_running_loop()
    timers = []

    def call_later(delay, callback):
        timer = loop.call_at(loop.time() + delay, callback)
        timers.append((delay, callback, timer))
        return timer

    monkeypatch.setattr(loop, "call_later", call_later)
    h = Harness(
        tmp_path, source_verifier=SourceVerifier(),
        physical_source=True, source_reporting_complete=True,
    )
    status = h.control.gates[(BackendOperation.status, None)] = Gate()
    pending = asyncio.create_task(h.start())
    await status.entered.wait()
    assert [timer[0] for timer in timers] == [5.0, 5.0]
    source_expire = timers[1][1]
    h.scheduler.advance(2.0)
    status.release(_source_status(h.a, None))
    await _drain_transport()
    h.scheduler.advance(0.1)
    await _drain_transport()
    assert len(h.control.calls(BackendOperation.status)) == 2
    assert len(timers) == 2
    assert timers[0][2].cancelled()
    assert not timers[1][2].cancelled()
    assert not pending.done()

    # Drive the single wall expiration while injected time is still at 22.1.
    source_expire()
    assert_error(await pending, ErrorCode.unsupported_source)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("source_result", ["absent", "mismatch"])
@pytest.mark.parametrize("cleanup", ["confirmed", "rejected", "timeout"])
async def test_unverified_source_cleanup_precedence_retains_exact_obligation(tmp_path, source_result, cleanup):
    verifier = SourceVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_source_status(h.b, source))
    b = await h.handle(h.b, ctx=context(lease=2))
    h.events.clear()
    if source_result == "mismatch":
        verifier.result = Err(error=diagnostic(ErrorCode.unsupported_source))
    h.control.results[BackendOperation.status].append(
        _source_status(h.a, source if source_result == "mismatch" else None),
    )
    if cleanup == "rejected":
        h.control.results[BackendOperation.disconnect].append(
            Err(error=diagnostic(ErrorCode.transport_failed)),
        )
    elif cleanup == "timeout":
        disconnect = h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = Gate()

    pending = asyncio.create_task(h.start())
    await _drain_transport()
    if source_result == "absent":
        assert not pending.done()
        h.scheduler.advance(5.0)
        await _drain_transport()
    if cleanup == "timeout":
        await asyncio.wait_for(disconnect.entered.wait(), timeout=1.0)
        assert not pending.done()
        h.scheduler.advance(5.0)
        await _drain_transport()
        assert pending.done()

    result = await pending
    assert_error(result, ErrorCode.unsupported_source if cleanup == "confirmed" else ErrorCode.cleanup_timeout)
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == 1
    assert calls[0]["target"]["receiver_id"] == h.a.receiver_id
    assert h.b.receiver_id in h.control.connected
    assert h.transport._streams[b.lease_id].handle == b
    assert (context().transport_lease_id in h.transport._streams) is (cleanup != "confirmed")
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    if cleanup == "timeout":
        disconnect.release()
        await _drain_transport()
        assert h.control.connected == {h.b.receiver_id}
        assert context().transport_lease_id not in h.transport._streams


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidated", ["cancelled", "replacement"])
async def test_late_source_verification_cannot_publish_an_invalidated_start(tmp_path, invalidated):
    verified = Gate()

    class WaitingVerifier(SourceVerifier):
        async def verify(self, requested, reported):
            await verified.wait()
            return await super().verify(requested, reported)

    h = Harness(
        tmp_path, source_verifier=WaitingVerifier(),
        physical_source=True, source_reporting_complete=True,
    )
    h.control.results[BackendOperation.status].append(_source_status(
        h.a, BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    ))
    pending = asyncio.create_task(h.start())
    await verified.entered.wait()
    if invalidated == "cancelled":
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        replacement = target("replacement")
        h.admit(replacement)
    verified.release()
    await _drain_transport()

    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    if invalidated == "cancelled":
        assert len(h.control.calls(BackendOperation.disconnect)) == 1
        assert h.control.connected == set()
    else:
        assert_error(await pending, ErrorCode.cleanup_timeout)
        assert h.control.calls(BackendOperation.disconnect) == []
        assert context().transport_lease_id in h.transport._streams


@pytest.mark.asyncio
async def test_physical_stream_requires_fresh_backend_source_verification(tmp_path):
    verifier = SourceVerifier()
    harness = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    harness.control.results[BackendOperation.status].append(
        _source_status(
            harness.a,
            BackendSource(type=1, width=1920, height=1080, x=0, y=0),
        )
    )

    result = await harness.start()

    assert isinstance(result, Ok), result
    assert verifier.calls == [("DP-1", BackendSource(
        type=1, width=1920, height=1080, x=0, y=0,
    ))]
    assert len(harness.control.calls(BackendOperation.status)) == 1


@pytest.mark.asyncio
async def test_physical_stream_source_refusal_disconnects_before_returning_error(tmp_path):
    verifier = SourceVerifier(Err(error=diagnostic(ErrorCode.unsupported_source)))
    harness = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    harness.control.results[BackendOperation.status].append(
        _source_status(
            harness.a,
            BackendSource(type=1, width=1920, height=1080, x=0, y=0),
        )
    )

    result = await harness.start()

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.unsupported_source
    assert harness.control.calls(BackendOperation.disconnect)
    assert harness.transport._streams == {}


def contract_status(record, *, address="192.0.2.10", muted=False):
    """Status envelope proving the exact daemon named by ``record``."""
    stream = {
        "device": "Living Room", "device_ip": address, "state": "streaming",
        "has_audio": True, "audio_muted": muted,
    }
    return {
        "ok": True, "state": "streaming", "device": "Living Room",
        "device_ip": address, "has_audio": True, "audio_muted": muted,
        "owner_token": record.owner_token,
        "instance_uuid": str(record.instance_uuid),
        "socket_path": record.socket_path,
        "protocol_version": record.protocol_version,
        "daemon_pid": record.daemon.pid,
        "daemon_start_ticks": record.daemon.start_ticks,
        "streams": [stream],
    }


class ContractProcess:
    """Gateable process port that journals the real adapter's argv dispatch."""

    def __init__(self, record):
        self.record = record
        self.journal = Journal()
        self.status_calls = 0
        self.gated_at = None
        self.gate = None

    def gate_next_status(self):
        gate = Gate()
        self.gate, self.gated_at = gate, self.status_calls + 1
        return gate

    def commands(self, operation):
        return [
            tuple(call["argv"]) for call in self.journal.calls("run")
            if tuple(call["argv"])[3] == operation
        ]

    def mutations(self):
        return [
            tuple(call["argv"]) for call in self.journal.calls("run")
            if tuple(call["argv"])[3] not in {"status", "discover", "devices"}
        ]

    async def run(self, spec, timeout, stdin=None):
        argv = tuple(spec.argv)
        self.journal.record("run", argv=argv)
        operation = argv[3]
        if operation == "status":
            self.status_calls += 1
            if self.gated_at == self.status_calls:
                gate, self.gate, self.gated_at = self.gate, None, None
                await gate.wait()
            return self._output(contract_status(self.record))
        target_text = argv[4] if len(argv) > 4 else None
        if operation in {"mute", "unmute"}:
            return self._output(contract_status(
                self.record, address=target_text, muted=operation == "mute",
            ))
        if operation == "disconnect":
            return self._output({"ok": True, "state": "idle"})
        return self._output({"ok": True, "state": "streaming"})

    @staticmethod
    def _output(payload):
        return Ok(value=CommandOutput(
            exit_code=0, stdout=json.dumps(payload).encode(), stderr=b"",
        ))


class ContractHarness(Harness):
    """The real control adapter composed with a gateable process port."""

    def __init__(self, tmp_path):
        self.process = ContractProcess(daemon())
        super().__init__(tmp_path)

    def factory(self, record):
        self.process.record = record
        return PublishedDoubletakeControl(
            self.process,
            ApplicationContractProfile(
                socket_path=record.socket_path,
                owner_token=record.owner_token,
                instance_uuid=record.instance_uuid,
                protocol_version=record.protocol_version,
            ),
        )


class _LegacyControl:
    """A control whose ``request`` predates the dispatch fence.

    It still satisfies the old four-parameter protocol shape, so nothing in the
    type system rejects it. Transport must refuse to dispatch a target-addressed
    state change through it rather than calling it unfenced.
    """

    def __init__(self, inner):
        self._inner = inner
        self.calls = []

    def subscribe(self, callback):
        return self._inner.subscribe(callback)

    async def handshake(self, owner_token, instance_uuid):
        return await self._inner.handshake(owner_token, instance_uuid)

    async def request(self, operation, target, payload, context):
        self.calls.append(operation)
        return await self._inner.request(operation, target, payload, context)


class _FenceDroppingWrapper:
    """Preserves the fenced signature but can discard the keyword.

    Signature inspection cannot tell this apart from an honest adapter, so the
    guarantee has to come from the inner adapter refusing to spawn unfenced.
    ``forward`` is switched off only after a stream exists, so the test reaches
    the dispatch fence instead of failing earlier at ownership revalidation.
    """

    def __init__(self, inner):
        self._inner = inner
        self.calls = 0
        self.forward = True

    def subscribe(self, callback):
        return self._inner.subscribe(callback)

    async def handshake(self, owner_token, instance_uuid):
        return await self._inner.handshake(owner_token, instance_uuid)

    async def request(self, operation, target, payload, context, *, dispatch_fence=None):
        self.calls += 1
        if self.forward:
            return await self._inner.request(
                operation, target, payload, context, dispatch_fence=dispatch_fence,
            )
        # Deliberately drop dispatch_fence to simulate a betraying decorator.
        return await self._inner.request(operation, target, payload, context)


class _WrappedHarness(ContractHarness):
    def __init__(self, tmp_path, wrapper):
        self.wrapper_factory = wrapper
        super().__init__(tmp_path)

    def factory(self, record):
        self.process.record = record
        key = record.instance_uuid
        if key not in self.controls:
            inner = PublishedDoubletakeControl(
                self.process,
                ApplicationContractProfile(
                    socket_path=record.socket_path,
                    owner_token=record.owner_token,
                    instance_uuid=record.instance_uuid,
                    protocol_version=record.protocol_version,
                ),
            )
            self.controls[key] = self.wrapper_factory(inner)
        return self.controls[key]


@pytest.mark.asyncio
async def test_legacy_control_without_a_fence_is_rejected_before_any_call(tmp_path):
    """F-5: a control that cannot be fenced must not receive a mutation at all."""
    h = _WrappedHarness(tmp_path, _LegacyControl)
    before = h.process.mutations()

    result = await h.start(h.a)

    # The transport fails closed. The surfaced code is a mapped cleanup/staleness
    # variant; the load-bearing evidence is that the control was never called and
    # no mutating command ever reached the process port.
    assert isinstance(result, Err), result
    wrapper = h.control
    assert isinstance(wrapper, _LegacyControl)
    assert wrapper.calls == [], wrapper.calls
    assert h.process.mutations() == before


@pytest.mark.asyncio
async def test_fence_dropping_wrapper_cannot_dispatch_a_mutation(tmp_path):
    """F-5: a signature-preserving decorator that drops the keyword still spawns nothing."""
    h = _WrappedHarness(tmp_path, _FenceDroppingWrapper)
    # Establish a stream while the wrapper still forwards the fence, so the
    # later mutation is evaluated at the dispatch boundary rather than failing
    # earlier during admission.
    handle = await h.handle()
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    wrapper = h.control
    assert isinstance(wrapper, _FenceDroppingWrapper)
    wrapper.forward = False
    before = h.process.mutations()
    calls_before = wrapper.calls

    result = await h.transport.set_muted(handle, True, context())

    assert isinstance(result, Err), result
    assert wrapper.calls > calls_before, "the wrapper was expected to be reached"
    # The inner adapter refused to spawn an unfenced state change.
    assert h.process.mutations() == before


def assert_error(result, code):
    assert isinstance(result, Err), result
    assert result.error.code is code


def test_old_endpoint_is_not_a_current_target():
    registry = TargetRegistry()
    old = target(endpoint_generation=1)
    registry.update(target(endpoint_generation=2), old.receiver_id)
    assert_error(registry.require_current(old), ErrorCode.stale_target)


def test_replacement_at_same_address_invalidates_the_previous_receiver():
    registry = TargetRegistry()
    registry.update(target(), target().receiver_id)
    registry.update(target("replacement"), target("replacement").receiver_id)
    assert_error(registry.require_current(target()), ErrorCode.stale_target)
    assert isinstance(registry.require_current(target("replacement")), Ok)


@pytest.mark.asyncio
async def test_two_receivers_connect_concurrently_and_controls_are_stream_local(tmp_path):
    h = Harness(tmp_path)
    gate = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.handle())
    await gate.entered.wait()
    b = await h.handle(h.b, ctx=context(lease=2))
    assert h.control.connected == {h.b.receiver_id}
    gate.release()
    a = await pending
    assert a.lease_id != b.lease_id
    assert a.backend_stream_id != b.backend_stream_id
    assert a.daemon_instance_uuid == h.registry.record.instance_uuid
    assert isinstance(await h.transport.start_audio(a, context()), Ok)
    assert isinstance(await h.transport.set_muted(a, True, context()), Ok)
    assert h.control.muted == {h.a.receiver_id: True}
    assert isinstance(await h.transport.stop_stream(a, context(generation=4)), Ok)
    assert h.control.connected == {h.b.receiver_id}
    assert h.control.calls(BackendOperation.disconnect)[0]["target"]["receiver_id"] == h.a.receiver_id
    ready = [event for event in h.events if event.kind is TransportEventKind.ready]
    assert {event.stream for event in ready} == {a, b}


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", ["receiver", "endpoint", "fingerprint", "host"])
async def test_replaced_targets_cannot_receive_active_commands(tmp_path, changed):
    h = Harness(tmp_path)
    handle = await h.handle()
    if changed == "receiver":
        fresh = target("replacement")
        h.admit(fresh)
    else:
        changes = {
            "endpoint": {"endpoint_generation": 2},
            "fingerprint": {"endpoint_fingerprint": "replacement"},
            "host": {"canonical_host": "192.0.2.55"},
        }
        h.transport.update_target(replace(h.a, **changes[changed]), h.a.receiver_id)
    before = len(h.control.journal.entries)
    assert_error(await h.transport.query_modes(h.a, context()), ErrorCode.stale_target)
    assert_error(await h.start(), ErrorCode.stale_target)
    assert_error(await h.transport.set_muted(handle, True, context()), ErrorCode.stale_target)
    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.stale_target)
    assert_error(await h.transport.begin_pairing(h.a, context()), ErrorCode.stale_target)
    assert len(h.control.journal.entries) == before


@pytest.mark.asyncio
async def test_exact_stop_uses_the_original_endpoint_after_receiver_moves(tmp_path):
    h = Harness(tmp_path)
    old = await h.handle()
    fresh = target(endpoint_generation=2, address="192.0.2.77")
    h.transport.update_target(fresh, h.a.receiver_id)
    assert isinstance(await h.transport.stop_stream(old, context(generation=8, endpoint_generation=2)), Ok)
    request = h.control.calls(BackendOperation.disconnect)[0]
    assert request["target"]["canonical_host"] == "192.0.2.10"
    assert request["target"]["endpoint_generation"] == 1
    stopped = [event for event in h.events if event.kind is TransportEventKind.stopped]
    assert stopped[0].stream == old
    assert stopped[0].endpoint_generation == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [target(endpoint_generation=2), target("replacement")])
async def test_target_only_disconnect_cannot_touch_a_replacement_at_the_old_address(tmp_path, replacement):
    h = Harness(tmp_path)
    old = await h.handle()
    h.transport.update_target(replacement, replacement.receiver_id)
    assert_error(await h.transport.stop_stream(old, context(generation=8)), ErrorCode.cleanup_timeout)
    assert h.control.calls(BackendOperation.disconnect) == []
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)


@pytest.mark.asyncio
async def test_replacement_connect_waits_for_old_stream_or_daemon_cleanup(tmp_path):
    h = Harness(tmp_path)
    await h.handle()
    replacement = target("replacement")
    h.admit(replacement)
    assert_error(await h.start(replacement, ctx=context(lease=2)), ErrorCode.cleanup_timeout)
    assert len(h.control.calls(BackendOperation.connect)) == 1


@pytest.mark.asyncio
async def test_shutdown_cannot_confirm_stop_ahead_of_an_inflight_connect(tmp_path):
    h = Harness(tmp_path)
    connect_gate = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    daemon_gate = h.registry.shutdown_gate = Gate()
    connect = asyncio.create_task(h.start())
    await connect_gate.entered.wait()
    shutdown = asyncio.create_task(h.transport.shutdown())
    for _ in range(30):
        await asyncio.sleep(0)
    assert h.control.calls(BackendOperation.disconnect) == []
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    connect_gate.release()
    assert isinstance(await connect, Err)
    await daemon_gate.entered.wait()
    daemon_gate.release()
    assert isinstance(await shutdown, Ok)
    assert h.control.connected == set()


@pytest.mark.asyncio
@pytest.mark.parametrize("after", ["handshake", "stream_lock"])
async def test_target_freshness_is_rechecked_after_each_deferred_admission(tmp_path, after):
    h = Harness(tmp_path)
    if after == "handshake":
        gate = h.control.handshake_gate = Gate()
        pending = asyncio.create_task(h.start())
    else:
        handle = await h.handle()
        assert isinstance(await h.transport.start_audio(handle, context()), Ok)
        gate = h.control.gates[(BackendOperation.mute, h.a.receiver_id)] = Gate()
        first = asyncio.create_task(h.transport.set_muted(handle, True, context()))
        await gate.entered.wait()
        pending = asyncio.create_task(h.transport.start_audio(handle, context()))
        await asyncio.sleep(0)
    await gate.entered.wait()
    h.transport.update_target(target("replacement"), target("replacement").receiver_id)
    gate.release()
    assert_error(await pending, ErrorCode.stale_target)
    if after == "handshake":
        assert h.control.calls(BackendOperation.connect) == []
    else:
        assert_error(await first, ErrorCode.stale_target)
        assert len(h.control.calls(BackendOperation.start_audio)) == 1
        assert not any(event.kind is TransportEventKind.mute_result for event in h.events)


@pytest.mark.asyncio
async def test_cancelled_start_before_capture_finishes_cannot_acquire_backend_resources(tmp_path):
    h = Harness(tmp_path)
    complete = Deferred()
    h.capture.queue_result("verify", complete)
    pending = asyncio.create_task(h.start())
    for _ in range(30):
        if h.capture.journal.calls("capture.verify"):
            break
        await asyncio.sleep(0)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    complete.resolve(Ok(value=None))
    for _ in range(30):
        await asyncio.sleep(0)
    assert h.control.calls(BackendOperation.connect) == []
    assert isinstance(await h.start(), Ok)


@pytest.mark.asyncio
async def test_virtual_connecting_returns_owned_handle_without_claiming_readiness(tmp_path):
    h = Harness(tmp_path)
    b = await h.handle(h.b, ctx=context(lease=2))
    h.events.clear()
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)

    result = await h.start(source=virtual_handle().source)

    assert isinstance(result, Ok), result
    assert result.value.lease_id == context().transport_lease_id
    assert h.transport._streams[result.value.lease_id].handle == result.value
    assert h.transport._streams[result.value.lease_id].ready is False
    assert h.transport._streams[b.lease_id].handle == b
    assert h.control.connected == {h.a.receiver_id, h.b.receiver_id}
    assert h.events == []
    assert h.control.calls(BackendOperation.disconnect) == []
    assert h.control.calls(BackendOperation.start_audio) == []
    assert isinstance(await h.transport.stop_stream(result.value, context()), Ok)
    assert h.control.connected == {h.b.receiver_id}
    assert h.control.calls(BackendOperation.disconnect)[0]["target"]["receiver_id"] == h.a.receiver_id


@pytest.mark.asyncio
@pytest.mark.parametrize("source,state", [
    (physical(), state) for state in (None, "idle", "discovering", "connecting", "pin_required")
] + [
    (virtual_handle().source, state) for state in (None, "idle", "discovering", "pin_required")
])
@pytest.mark.parametrize("cleanup", ["confirmed", "rejected", "timeout"])
async def test_connect_acceptance_without_streaming_does_not_claim_video_readiness(tmp_path, source, state, cleanup):
    h = Harness(tmp_path)
    b = await h.handle(h.b, ctx=context(lease=2))
    h.events.clear()
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state=state,
    )))
    # Queued replies replace the fake's effects; model the possible acquisition.
    h.control.connected.add(h.a.receiver_id)
    if cleanup == "rejected":
        h.control.results[BackendOperation.disconnect].append(
            Err(error=diagnostic(ErrorCode.transport_failed)),
        )
    elif cleanup == "timeout":
        gate = h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = Gate()

    pending = asyncio.create_task(h.start(source=source))
    if cleanup == "timeout":
        if state in ("connecting", "pin_required") and isinstance(source, PhysicalMonitorSource):
            # The streaming budget must expire before refusal and cleanup.
            await _drain_transport()
            h.scheduler.advance(CONNECT_STREAMING_TIMEOUT)
            await _drain_transport()
        await asyncio.wait_for(gate.entered.wait(), timeout=1.0)
        h.scheduler.advance(5.0)
        await _drain_transport()
        assert pending.done()
    elif state in ("connecting", "pin_required") and isinstance(source, PhysicalMonitorSource):
        # Progress must expire without streaming evidence instead of claiming readiness.
        await _drain_transport()
        assert not pending.done()
        h.scheduler.advance(CONNECT_STREAMING_TIMEOUT)
        await _drain_transport()
    result = await pending

    assert_error(result, ErrorCode.unsupported_source if cleanup == "confirmed" else ErrorCode.cleanup_timeout)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == 1
    assert calls[0]["target"]["receiver_id"] == h.a.receiver_id
    assert calls[0]["target"]["canonical_host"] == h.a.canonical_host
    assert calls[0]["target"]["endpoint_generation"] == h.a.endpoint_generation
    assert h.b.receiver_id in h.control.connected
    assert h.transport._streams[b.lease_id].handle == b
    assert (context().transport_lease_id in h.transport._streams) is (cleanup != "confirmed")
    assert not any(h.control.calls(operation) for operation in (
        BackendOperation.begin_pairing, BackendOperation.submit_pairing,
    ))
    if cleanup == "timeout":
        gate.release()
        await _drain_transport()
        assert h.control.connected == {h.b.receiver_id}
        assert context().transport_lease_id not in h.transport._streams


@pytest.mark.asyncio
async def test_connecting_ack_waits_for_streaming_evidence(tmp_path):
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    reported = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    # The daemon's first snapshot still shows the handshake in flight.
    h.control.results[BackendOperation.status].append(_source_status(h.a, None, "connecting"))
    # The streaming snapshot, then the fresh snapshot the source verifier reads.
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))

    pending = asyncio.create_task(h.start())
    await _drain_transport()

    assert not pending.done()
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.control.calls(BackendOperation.disconnect) == []

    h.scheduler.advance(SOURCE_POLL_INTERVAL)
    await _drain_transport()
    result = await pending

    assert isinstance(result, Ok), result
    assert result.value.source_connector == "DP-1"
    assert any(event.kind is TransportEventKind.ready for event in h.events)
    assert h.control.calls(BackendOperation.disconnect) == []


@pytest.mark.asyncio
async def test_connecting_ack_without_streaming_evidence_expires_the_permission_wait(tmp_path):
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_source_status(h.a, None, "connecting"))

    pending = asyncio.create_task(h.start())
    await _drain_transport()
    assert not pending.done()
    # A connecting stream without a source is the permission prompt: it is
    # allowed far past the connect budget, and only the permission ceiling ends it.
    h.scheduler.advance(CONNECT_STREAMING_TIMEOUT)
    await _drain_transport()
    assert not pending.done()
    h.scheduler.advance(PERMISSION_WAIT_TIMEOUT)
    await _drain_transport()
    result = await pending

    assert_error(result, ErrorCode.unsupported_source)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1


@pytest.mark.asyncio
async def test_connecting_ack_surfaces_a_credential_prompt_immediately(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    empty_status = Ok(value=StatusReply(
        state="idle", device=None, target=None, has_audio=False, audio_muted=False,
        needs_credential=False, credential_kind=None, streams=(),
    ))
    h.control.results[BackendOperation.status].extend([empty_status] * 10)

    pending = asyncio.create_task(h.start())
    await _drain_transport()
    assert not pending.done()
    requests = [event for event in h.events if event.kind is TransportEventKind.credential_request]
    assert len(requests) == 1
    assert requests[0].payload.lifecycle == "live"
    assert requests[0].payload.request.target.canonical_host == h.a.canonical_host
    h.scheduler.advance(PERMISSION_WAIT_TIMEOUT)
    await _drain_transport()
    result = await pending

    assert_error(result, ErrorCode.unsupported_source)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("ready", [False, True])
async def test_audio_start_refusal_preserves_its_failure_event(tmp_path, ready):
    h = Harness(tmp_path)
    handle = await h.handle()
    # Preserve the old test's pre-ready audio branch without admitting an
    # unconfirmed connect through the public start API.
    h.transport._streams[handle.lease_id].ready = ready
    h.control.results[BackendOperation.start_audio].append(Err(error=diagnostic(ErrorCode.audio_denied)))
    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_denied)
    if ready:
        assert h.events[-1].kind is TransportEventKind.audio_failed
    else:
        assert h.events[-1].kind is TransportEventKind.audio_start_failed


@pytest.mark.asyncio
async def test_wrong_daemon_handshake_cannot_admit_any_backend_command(tmp_path):
    h = Harness(tmp_path)
    h.control.handshake_wrong = True
    assert_error(await h.start(), ErrorCode.ownership_mismatch)
    assert h.control.journal.entries == []


@pytest.mark.asyncio
@pytest.mark.parametrize("ctx", [context(generation=2), context(lease=7)])
async def test_stale_session_or_lease_cannot_change_active_audio(tmp_path, ctx):
    h = Harness(tmp_path)
    handle = await h.handle()
    assert_error(await h.transport.start_audio(handle, ctx), ErrorCode.stale_event)
    assert_error(await h.transport.set_muted(handle, True, ctx), ErrorCode.stale_event)
    assert h.control.calls(BackendOperation.start_audio) == []
    assert h.control.calls(BackendOperation.mute) == []


@pytest.mark.asyncio
async def test_stop_timeout_retains_exact_handle_until_late_ack_and_allows_retry(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    gate = h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.transport.stop_stream(handle, context(generation=3)))
    await gate.entered.wait()
    h.scheduler.advance(5)
    assert_error(await pending, ErrorCode.cleanup_timeout)
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    assert_error(await h.start(ctx=context(lease=2)), ErrorCode.cleanup_timeout)
    gate.release()
    for _ in range(30):
        if any(event.kind is TransportEventKind.stopped for event in h.events):
            break
        await asyncio.sleep(0)
    assert isinstance(await h.transport.stop_stream(handle, context(generation=3)), Ok)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert isinstance(await h.start(ctx=context(lease=2)), Ok)


@pytest.mark.asyncio
async def test_rejected_stop_reply_retains_ownership_and_can_be_retried(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    h.control.results[BackendOperation.disconnect].append(Err(error=diagnostic(ErrorCode.transport_failed)))
    assert_error(await h.transport.stop_stream(handle, context()), ErrorCode.cleanup_timeout)
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    assert isinstance(await h.transport.stop_stream(handle, context()), Ok)
    assert len(h.control.calls(BackendOperation.disconnect)) == 2


@pytest.mark.asyncio
async def test_failed_unmute_preserves_last_confirmed_mute(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    assert isinstance(await h.transport.set_muted(handle, True, context()), Ok)
    h.control.results[BackendOperation.unmute].append(Err(error=diagnostic(ErrorCode.audio_mute_failed)))
    assert_error(await h.transport.set_muted(handle, False, context()), ErrorCode.audio_mute_failed)
    assert h.events[-1].payload == MutePayload(muted=True, ok=False)
    assert h.control.muted == {h.a.receiver_id: True}


@pytest.mark.asyncio
async def test_backend_exception_text_is_not_copied_into_transport_events(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(RuntimeError("private-exception-canary"))
    result = await h.start()
    assert_error(result, ErrorCode.transport_failed)
    assert "private-exception-canary" not in repr(result)
    assert "private-exception-canary" not in repr(h.events)
    assert h.control.connected == set()


@pytest.mark.asyncio
async def test_shutdown_callers_join_one_daemon_cleanup(tmp_path):
    h = Harness(tmp_path)
    await h.handle()
    gate = h.registry.shutdown_gate = Gate()
    first = asyncio.create_task(h.transport.shutdown())
    await gate.entered.wait()
    second = asyncio.create_task(h.transport.shutdown())
    for _ in range(20):
        await asyncio.sleep(0)
    gate.release()
    assert isinstance(await first, Ok)
    assert isinstance(await second, Ok)
    assert h.registry.shutdown_calls == 1


@pytest.mark.asyncio
async def test_removing_a_replacement_does_not_make_old_address_cleanup_safe(tmp_path):
    h = Harness(tmp_path)
    old = await h.handle()
    replacement = target("replacement")
    h.transport.update_target(replacement, replacement.receiver_id)
    h.transport.update_target(None, replacement.receiver_id)
    assert_error(await h.transport.stop_stream(old, context()), ErrorCode.cleanup_timeout)
    assert h.control.calls(BackendOperation.disconnect) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["query", "start", "pair"])
async def test_target_is_rechecked_after_deferred_daemon_admission(tmp_path, operation):
    h = Harness(tmp_path)
    gate = h.registry.gate = Gate()
    command = {
        "query": lambda: h.transport.query_modes(h.a, context()),
        "start": h.start,
        "pair": lambda: h.transport.begin_pairing(h.a, context(lease=None)),
    }[operation]
    pending = asyncio.create_task(command())
    await gate.entered.wait()
    h.transport.update_target(target(endpoint_generation=2), h.a.receiver_id)
    gate.release()
    assert_error(await pending, ErrorCode.stale_target)
    assert h.control.journal.entries == []


@pytest.mark.asyncio
async def test_target_is_rechecked_after_capture_verification(tmp_path):
    h = Harness(tmp_path)
    completion = Deferred()
    h.capture.queue_result("verify", completion)
    pending = asyncio.create_task(h.start())
    for _ in range(20):
        if h.capture.journal.calls("capture.verify"):
            break
        await asyncio.sleep(0)
    assert h.capture.journal.calls("capture.verify")
    h.transport.update_target(target(endpoint_generation=2), h.a.receiver_id)
    completion.resolve(Ok(value=None))
    assert_error(await pending, ErrorCode.stale_target)
    assert h.control.calls(BackendOperation.connect) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("source", [physical("window:4"), "DP-1", object()])
async def test_nonphysical_or_untyped_mirror_source_never_connects(tmp_path, source):
    h = Harness(tmp_path)
    assert_error(await h.start(source=source), ErrorCode.unsupported_source)
    assert h.control.calls(BackendOperation.connect) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("capability,source", [
    ("physical_source", physical()), ("virtual_source", virtual_handle().source),
])
async def test_unaffirmed_source_capability_performs_no_connect_io(tmp_path, capability, source):
    h = Harness(tmp_path, **{capability: False})
    assert_error(await h.start(source=source), ErrorCode.unsupported_source)
    assert h.control.journal.entries == []


@pytest.mark.asyncio
async def test_verified_virtual_source_is_consumed_without_touching_its_helper(tmp_path):
    h = Harness(tmp_path)
    display = virtual_handle()
    handle = await h.handle(source=display.source)
    assert h.capture.journal.entries == []
    assert isinstance(await h.transport.stop_stream(handle, context()), Ok)
    assert display.helper == ProcessIdentity(pid=4001, start_ticks=90001)
    assert h.control.calls(BackendOperation.connect)[0]["payload"].kind == "ConnectPayload"


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_connect_records_audio_intent_and_only_separate_audio_start_enables_it(tmp_path, enabled):
    h = Harness(tmp_path)
    handle = await h.handle(enabled=enabled)
    assert h.control.audio == set()
    assert h.control.calls(BackendOperation.start_audio) == []
    connect = h.control.calls(BackendOperation.connect)[0]
    assert connect["payload"].kind == "ConnectPayload"
    result = await h.transport.start_audio(handle, context(audio_operation_id=OperationId(UUID(int=30))))
    if enabled:
        assert isinstance(result, Ok)
        assert h.control.audio == {h.a.receiver_id}
        event = next(event for event in h.events if event.kind is TransportEventKind.audio_recovered)
        assert event.stream == handle
        assert event.context.audio_operation_id == OperationId(UUID(int=30))
    else:
        assert_error(result, ErrorCode.unsupported_operation)
        assert h.control.calls(BackendOperation.start_audio) == []
        assert not any(event.kind is TransportEventKind.audio_start_failed for event in h.events)


@pytest.mark.asyncio
async def test_video_only_stream_records_disabled_audio_distinct_from_unavailable(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle(enabled=False)
    audio = h.transport._streams[handle.lease_id].audio
    assert audio is AudioState.Disabled
    assert audio is not AudioState.Unavailable


@pytest.mark.asyncio
async def test_video_only_stream_rejects_mute_without_backend_io(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle(enabled=False)
    before = list(h.control.journal.entries)
    result = await h.transport.set_muted(handle, True, context())
    assert h.control.journal.entries == before
    assert_error(result, ErrorCode.audio_unavailable)


@pytest.mark.asyncio
async def test_audio_capability_failure_preserves_video_and_disables_mute(tmp_path):
    h = Harness(tmp_path, audio_restart=False)
    handle = await h.handle()
    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_unavailable)
    assert_error(await h.transport.set_muted(handle, True, context()), ErrorCode.audio_unavailable)
    assert h.control.connected == {h.a.receiver_id}
    assert h.control.calls(BackendOperation.start_audio) == []
    assert h.control.calls(BackendOperation.mute) == []


def _audio_status(
    receiver, *, stream_audio, top_audio, state="streaming", muted=False, duplicates=False,
):
    stream = {
        "device": "Receiver", "device_ip": receiver.canonical_host,
        "state": state, "has_audio": stream_audio, "audio_muted": muted,
    }
    streams = [stream, dict(stream)] if duplicates else [stream]
    decoded = decode_status({
        "ok": True, "state": state, "has_audio": top_audio, "audio_muted": muted,
        "device": None if state == "connecting" else "Receiver",
        "device_ip": None if state == "connecting" else receiver.canonical_host,
        "streams": streams,
    })
    assert isinstance(decoded, StatusReply), decoded
    return Ok(value=decoded)


# The published backend starts audio with the stream and exposes no separate
# audio operation, so the daemon's own report is the only audio evidence the
# application can have for such a composition.
@pytest.mark.asyncio
async def test_stream_reporting_audio_confirms_audio_without_a_backend_operation(tmp_path):
    h = Harness(tmp_path, audio_restart=False)
    handle = await h.handle()
    h.control.results[BackendOperation.status].append(
        _audio_status(h.a, stream_audio=True, top_audio=True)
    )

    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    assert h.control.calls(BackendOperation.start_audio) == []
    confirmed = next(event for event in h.events if event.kind is TransportEventKind.audio_recovered)
    assert confirmed.stream == handle
    assert h.transport._streams[handle.lease_id].audio is AudioState.Enabled
    # Confirmed audio makes the receiver-local mute command usable again.
    assert isinstance(await h.transport.set_muted(handle, True, context()), Ok)
    assert len(h.control.calls(BackendOperation.mute)) == 1


@pytest.mark.asyncio
async def test_stream_reporting_no_audio_keeps_the_typed_refusal(tmp_path):
    h = Harness(tmp_path, audio_restart=False)
    handle = await h.handle()
    h.control.results[BackendOperation.status].append(
        _audio_status(h.a, stream_audio=False, top_audio=False)
    )

    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_unavailable)
    assert h.control.calls(BackendOperation.start_audio) == []
    assert h.transport._streams[handle.lease_id].audio is AudioState.Unavailable
    failed = h.events[-1]
    assert failed.kind is TransportEventKind.audio_failed
    assert failed.payload.diagnostic.code is ErrorCode.audio_unavailable
    assert h.control.calls(BackendOperation.mute) == []


@pytest.mark.asyncio
async def test_a_duplicated_stream_entry_never_confirms_audio(tmp_path):
    h = Harness(tmp_path, audio_restart=False)
    handle = await h.handle()
    h.control.results[BackendOperation.status].append(
        _audio_status(h.a, stream_audio=True, top_audio=True, duplicates=True)
    )

    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_unavailable)
    assert h.transport._streams[handle.lease_id].audio is AudioState.Unavailable


@pytest.mark.asyncio
async def test_a_still_connecting_stream_never_confirms_audio(tmp_path):
    h = Harness(tmp_path, audio_restart=False)
    handle = await h.handle()
    # A connecting stream may carry an audio flag, but audio is only confirmed
    # by a stream the backend already reports as streaming.
    h.control.results[BackendOperation.status].append(
        _audio_status(h.a, stream_audio=True, top_audio=False, state="connecting")
    )

    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_unavailable)
    assert h.transport._streams[handle.lease_id].audio is AudioState.Unavailable


@pytest.mark.asyncio
async def test_another_target_s_stream_audio_never_confirms_this_stream(tmp_path):
    h = Harness(tmp_path, audio_restart=False)
    handle = await h.handle()
    h.control.results[BackendOperation.status].append(
        _audio_status(h.b, stream_audio=True, top_audio=True)
    )

    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_unavailable)
    assert h.transport._streams[handle.lease_id].audio is AudioState.Unavailable


@pytest.mark.asyncio
async def test_failed_audio_can_retry_on_the_same_stream_and_display_tokens(tmp_path):
    h = Harness(tmp_path)
    display = virtual_handle()
    handle = await h.handle(source=display.source)
    h.control.results[BackendOperation.start_audio].append(Err(error=diagnostic(ErrorCode.audio_denied)))
    assert_error(await h.transport.start_audio(handle, context()), ErrorCode.audio_denied)
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    assert len(h.control.calls(BackendOperation.connect)) == 1
    assert {event.stream for event in h.events} == {handle}
    assert h.capture.journal.entries == []


@pytest.mark.asyncio
async def test_wrong_mute_ack_does_not_confirm_a_state_change(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    h.control.results[BackendOperation.mute].append(Ok(value=AckReply(
        operation="mute", target=h.b.canonical_host, muted=True,
    )))
    assert_error(await h.transport.set_muted(handle, True, context()), ErrorCode.audio_mute_failed)
    results = [event for event in h.events if event.kind is TransportEventKind.mute_result]
    assert results[-1].payload == MutePayload(muted=False, ok=False)
    assert isinstance(await h.transport.set_muted(handle, True, context()), Ok)
    assert h.events[-1].payload == MutePayload(muted=True, ok=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["backend_stream_id", "lease_id", "daemon_instance_uuid", "start_operation_id"])
async def test_forged_handles_cannot_control_or_release_an_owned_stream(tmp_path, field):
    h = Harness(tmp_path)
    handle = await h.handle()
    wrong = replace(handle, **{field: "foreign" if field == "backend_stream_id" else UUID(int=999)})
    before = len(h.control.journal.entries)
    assert_error(await h.transport.stop_stream(wrong, context()), ErrorCode.stale_event)
    assert_error(await h.transport.start_audio(wrong, context()), ErrorCode.stale_event)
    assert_error(await h.transport.set_muted(wrong, True, context()), ErrorCode.stale_event)
    assert len(h.control.journal.entries) == before
    assert isinstance(await h.transport.stop_stream(handle, context()), Ok)


@pytest.mark.asyncio
async def test_daemon_exit_invalidates_its_streams_without_scheduling_restart(tmp_path):
    h = Harness(tmp_path)
    a = await h.handle()
    b = await h.handle(h.b, ctx=context(lease=2))
    h.registry.emit("exit")
    notices = [event for event in h.events if event.kind is TransportEventKind.daemon_exit]
    assert {event.stream for event in notices} == {a, b}
    assert_error(await h.transport.start_audio(a, context()), ErrorCode.stale_event)
    assert h.registry.restart_calls == 0
    h.registry.emit("exit")
    assert len([event for event in h.events if event.kind is TransportEventKind.daemon_exit]) == 2


@pytest.mark.asyncio
async def test_daemon_exit_during_connect_cannot_publish_a_late_ready(tmp_path):
    h = Harness(tmp_path)
    gate = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.start())
    await gate.entered.wait()
    h.registry.emit("exit")
    gate.release()
    assert_error(await pending, ErrorCode.cleanup_timeout)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    assert h.registry.restart_calls == 0


@pytest.mark.asyncio
async def test_daemon_exit_during_mode_query_rejects_the_old_reply(tmp_path):
    h = Harness(tmp_path)
    gate = h.control.gates[(BackendOperation.query_modes, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.transport.query_modes(h.a, context(lease=None)))
    await gate.entered.wait()
    h.registry.emit("exit")
    gate.release()
    assert_error(await pending, ErrorCode.stale_event)


@pytest.mark.asyncio
async def test_old_daemon_and_ambiguous_backend_notices_cannot_change_new_streams(tmp_path):
    h = Harness(tmp_path)
    old = await h.handle()
    h.registry.emit("exit")
    h.registry.record = daemon(10)
    current = await h.handle(ctx=context(lease=2))
    count = len(h.events)
    h.registry.emit("ready", old.daemon_instance_uuid)
    h.registry.emit("exit", old.daemon_instance_uuid)
    h.control.emit(BackendNotice(kind=BackendNoticeKind.stream, target=h.a.canonical_host))
    h.factory(h.registry.record).emit(BackendNotice(kind=BackendNoticeKind.failed, target=h.b.canonical_host))
    assert len(h.events) == count
    assert isinstance(await h.transport.start_audio(current, context(lease=2)), Ok)
    assert h.factory(h.registry.record).audio == {h.a.receiver_id}


@pytest.mark.asyncio
async def test_first_old_daemon_exit_after_new_daemon_stream_preserves_current_controls(tmp_path):
    h = Harness(tmp_path)
    old = await h.handle()
    h.registry.record = daemon(10)
    current = await h.handle(h.b, ctx=context(lease=2))
    assert current.daemon_instance_uuid != old.daemon_instance_uuid
    assert isinstance(await h.transport.start_audio(current, context(lease=2)), Ok)

    # The first exit for the old daemon arrives only after the new stream is live.
    h.registry.emit("exit", old.daemon_instance_uuid)
    exited = [event.stream for event in h.events if event.kind is TransportEventKind.daemon_exit]
    assert exited == [old]
    assert isinstance(await h.transport.set_muted(current, True, context(lease=2)), Ok)
    current_control = h.factory(h.registry.record)
    assert current_control.muted == {h.b.receiver_id: True}
    assert isinstance(await h.transport.stop_stream(current, context(lease=2)), Ok)
    assert current_control.connected == set()


@pytest.mark.asyncio
async def test_target_local_connect_failure_preserves_other_receiver(tmp_path):
    h = Harness(tmp_path)
    a = await h.handle()
    h.control.results[BackendOperation.connect].append(Err(error=diagnostic(ErrorCode.receiver_rejected)))
    assert_error(await h.start(h.b, ctx=context(lease=2)), ErrorCode.receiver_rejected)
    assert h.control.connected == {h.a.receiver_id}
    assert isinstance(await h.transport.start_audio(a, context()), Ok)
    assert h.control.calls(BackendOperation.disconnect) == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    AckReply(operation="disconnect", target="192.0.2.10"),
    AckReply(operation="connect", target="192.0.2.11"),
])
async def test_wrong_connect_reply_never_becomes_ready(tmp_path, reply):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=reply))
    result = await h.start()
    assert isinstance(result, Err)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


@pytest.mark.asyncio
@pytest.mark.parametrize("supported", [True, False])
async def test_unknown_pre_stream_modes_are_none_without_inventing_sizes(tmp_path, supported):
    h = Harness(tmp_path, query_modes=supported)
    result = await h.transport.query_modes(h.a, context(lease=None))
    assert isinstance(result, Ok)
    assert result.value is None
    assert len(h.control.calls(BackendOperation.query_modes)) == int(supported)


@pytest.mark.asyncio
async def test_overlapping_pairing_is_authorized_once_per_receiver(tmp_path):
    h = Harness(tmp_path)
    ctx = context(lease=None)
    a, b = await asyncio.gather(
        h.transport.begin_pairing(h.a, ctx), h.transport.begin_pairing(h.b, ctx),
    )
    assert isinstance(a, Ok) and isinstance(b, Ok)
    assert a.value.challenge_id != b.value.challenge_id
    duplicate = await h.transport.begin_pairing(h.a, ctx)
    assert isinstance(duplicate, Err)
    results = await asyncio.gather(
        h.transport.submit_pairing(a.value.challenge_id, SensitiveText("8496"), ctx),
        h.transport.submit_pairing(b.value.challenge_id, SensitiveText("1537"), ctx),
    )
    assert [result.kind for result in results] == ["Trusted", "Trusted"]
    assert len(h.control.calls(BackendOperation.begin_pairing)) == 2
    assert len(h.control.calls(BackendOperation.submit_pairing)) == 2
    assert len(h.control.calls(BackendOperation.commit_pairing)) == 2
    assert "8496" not in repr(h.control.journal)
    assert "1537" not in repr(h.events)


@pytest.mark.asyncio
async def test_replacement_retires_active_pairing_before_input_can_reach_backend(tmp_path):
    h = Harness(tmp_path)
    ctx = context(lease=None)
    begun = await h.transport.begin_pairing(h.a, ctx)
    assert isinstance(begun, Ok)
    h.transport.update_target(target("replacement"), target("replacement").receiver_id)
    result = await h.transport.submit_pairing(begun.value.challenge_id, SensitiveText("8496"), ctx)
    assert result.kind != "Trusted"
    assert h.control.calls(BackendOperation.submit_pairing) == []
    assert h.control.calls(BackendOperation.cancel_pairing) == []
    assert h.control.calls(BackendOperation.revoke_pairing) == []


@pytest.mark.asyncio
async def test_trust_cleanup_blocks_stream_start_and_forget_requires_actual_stop(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    # The caller cannot evade the coordinator's lease guard by omitting it.
    assert_error(await h.transport.forget_trust(h.a.receiver_id, context(lease=None)), ErrorCode.invalid_input)
    assert isinstance(await h.transport.stop_stream(handle, context()), Ok)
    ch = await h.transport.begin_pairing(h.a, context(lease=None))
    assert isinstance(ch, Ok)
    h.control.results[BackendOperation.cancel_pairing].append(Err(error=diagnostic(ErrorCode.keyring_unavailable)))
    assert isinstance(await h.transport.cancel_pairing(h.a.receiver_id, ch.value.challenge_id, context(lease=None)), Err)
    before = len(h.control.calls(BackendOperation.connect))
    assert_error(await h.start(), ErrorCode.trust_cleanup_required)
    assert len(h.control.calls(BackendOperation.connect)) == before
    assert isinstance(await h.transport.retry_revocation(h.a.receiver_id, context(lease=None)), Ok)


@pytest.mark.asyncio
async def test_late_connect_success_after_endpoint_change_stays_cleanup_uncertain(tmp_path):
    h = Harness(tmp_path)
    gate = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.start())
    await gate.entered.wait()
    h.transport.update_target(target("replacement"), target("replacement").receiver_id)
    gate.release()
    assert_error(await pending, ErrorCode.cleanup_timeout)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    uncertain = [event for event in h.events if event.kind is TransportEventKind.failed]
    assert uncertain[-1].stream is not None
    assert h.control.calls(BackendOperation.disconnect) == []


@pytest.mark.asyncio
async def test_cancelled_connect_waiter_still_releases_late_success(tmp_path):
    h = Harness(tmp_path)
    gate = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.start())
    await gate.entered.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    gate.release()
    for _ in range(40):
        if h.control.calls(BackendOperation.disconnect):
            break
        await asyncio.sleep(0)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.control.connected == set()
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


@pytest.mark.asyncio
async def test_cancelled_waiter_after_ready_still_releases_the_completed_acquisition(tmp_path):
    h = Harness(tmp_path)
    pending = asyncio.create_task(h.start())

    def cancel_on_ready(event):
        if event.kind is TransportEventKind.ready:
            pending.cancel()

    h.transport.subscribe(cancel_on_ready)
    with pytest.raises(asyncio.CancelledError):
        await pending
    for _ in range(40):
        if h.control.calls(BackendOperation.disconnect):
            break
        await asyncio.sleep(0)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.control.connected == set()
    assert h.events[-1].kind is TransportEventKind.stopped


@pytest.mark.asyncio
async def test_connect_timeout_keeps_the_late_acquisition_observed(tmp_path):
    h = Harness(tmp_path)
    gate = h.control.gates[(BackendOperation.connect, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.start())
    await gate.entered.wait()
    h.scheduler.advance(5)
    assert_error(await pending, ErrorCode.transport_failed)
    gate.release()
    for _ in range(40):
        if h.control.calls(BackendOperation.disconnect):
            break
        await asyncio.sleep(0)
    assert h.control.connected == set()
    assert len(h.control.calls(BackendOperation.disconnect)) == 1


@pytest.mark.asyncio
async def test_shutdown_confirms_daemon_release_and_closes_subscriptions(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    assert isinstance(await h.transport.shutdown(), Ok)
    assert h.control.connected == set()
    assert h.control.closed
    count = len(h.events)
    h.registry.emit("exit", handle.daemon_instance_uuid)
    assert len(h.events) == count
    assert isinstance(await h.start(), Err)


@pytest.mark.asyncio
async def test_shutdown_does_not_claim_cleanup_when_registry_cannot_confirm_it(tmp_path):
    h = Harness(tmp_path)
    await h.handle()
    h.transport.update_target(target("replacement"), target("replacement").receiver_id)
    h.registry.shutdown_result = Err(error=diagnostic(ErrorCode.cleanup_timeout))
    assert_error(await h.transport.shutdown(), ErrorCode.cleanup_timeout)
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)


@pytest.mark.asyncio
async def test_expired_challenge_allows_fresh_pairing_after_confirmed_cleanup(tmp_path):
    h = Harness(tmp_path)
    first = await h.transport.begin_pairing(h.a, context(lease=None))
    assert isinstance(first, Ok)
    h.scheduler.advance(120)
    for _ in range(40):
        if h.control.calls(BackendOperation.cancel_pairing):
            break
        await asyncio.sleep(0)
    for _ in range(20):
        await asyncio.sleep(0)
    fence = h.fences.get(h.a.receiver_id)
    fresh_context = context(lease=None, trust_generation=fence.trust_generation)
    second = await h.transport.begin_pairing(h.a, fresh_context)
    assert isinstance(second, Ok), second
    assert second.value.challenge_id != first.value.challenge_id
    assert isinstance(await h.transport.cancel_pairing(h.a.receiver_id, second.value.challenge_id, fresh_context), Ok)


@pytest.mark.asyncio
async def test_pairing_can_follow_a_committed_receiver_to_a_new_endpoint(tmp_path):
    h = Harness(tmp_path)
    ctx = context(lease=None)
    begun = await h.transport.begin_pairing(h.a, ctx)
    assert isinstance(begun, Ok)
    assert (await h.transport.submit_pairing(begun.value.challenge_id, SensitiveText("8496"), ctx)).kind == "Trusted"
    fresh = target(endpoint_generation=2, address="192.0.2.77")
    h.transport.update_target(fresh, h.a.receiver_id)
    new_context = context(lease=None, endpoint_generation=2)
    next_pairing = await h.transport.begin_pairing(fresh, new_context)
    assert isinstance(next_pairing, Ok), next_pairing
    assert (await h.transport.submit_pairing(next_pairing.value.challenge_id, SensitiveText("1537"), new_context)).kind == "Trusted"
    assert h.control.calls(BackendOperation.commit_pairing)[-1]["target"]["canonical_host"] == "192.0.2.77"


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [BackendOperation.submit_pairing, BackendOperation.prepare_pairing, BackendOperation.commit_pairing])
@pytest.mark.parametrize("invalidation", ["cancel", "invalid", "endpoint", "replacement", "daemon"])
async def test_transport_and_real_keyring_keep_late_pairing_behind_compensation(tmp_path, stage, invalidation):
    h = Harness(tmp_path)
    ctx = context(lease=None)
    begun = await h.transport.begin_pairing(h.a, ctx)
    assert isinstance(begun, Ok)
    gate = h.control.gates[(stage, h.a.receiver_id)] = Gate()
    submitting = asyncio.create_task(h.transport.submit_pairing(begun.value.challenge_id, SensitiveText("8496"), ctx))
    await gate.entered.wait()
    cleanup = None
    if invalidation in ("cancel", "invalid"):
        operation = h.transport.cancel_pairing if invalidation == "cancel" else h.transport.mark_invalid
        args = (h.a.receiver_id, begun.value.challenge_id, ctx) if invalidation == "cancel" else (h.a.receiver_id, ctx)
        cleanup = asyncio.create_task(operation(*args))
    elif invalidation == "endpoint":
        h.transport.update_target(target(endpoint_generation=2, address="192.0.2.77"), h.a.receiver_id)
    elif invalidation == "replacement":
        replacement = target("replacement")
        h.admit(replacement)
    else:
        h.registry.emit("exit")
    for _ in range(20):
        await asyncio.sleep(0)
    assert h.fences.get(h.a.receiver_id).active_challenge_id is None
    assert h.control.calls(BackendOperation.revoke_pairing) == []
    gate.release()
    result = await submitting
    assert result.kind != "Trusted"
    assert result.credential_ref is None
    if cleanup is not None:
        assert isinstance(await cleanup, Ok)
    if invalidation in ("replacement", "daemon"):
        assert result.kind == "TrustCleanupRequired"
        assert h.control.calls(BackendOperation.cancel_pairing) == []
        assert h.control.calls(BackendOperation.revoke_pairing) == []
    else:
        operations = [call["operation"] for _, call in h.control.journal.entries]
        assert operations[-1] is BackendOperation.revoke_pairing
        assert operations.index(stage) < len(operations) - 1
        assert (await h.credentials.load_credential_ref(h.a.receiver_id)).value is None
    assert list(tmp_path.rglob("*.json")) == []


@pytest.mark.asyncio
async def test_unconfirmed_old_trust_blocks_replacement_pairing_and_start_at_its_address(tmp_path):
    h = Harness(tmp_path)
    begun = await h.transport.begin_pairing(h.a, context(lease=None))
    assert isinstance(begun, Ok)
    replacement = target("replacement")
    h.admit(replacement)
    result = await h.transport.submit_pairing(begun.value.challenge_id, SensitiveText("8496"), context(lease=None))
    assert result.kind == "TrustCleanupRequired"
    assert_error(await h.start(replacement, ctx=context(lease=2)), ErrorCode.trust_cleanup_required)
    assert_error(await h.transport.begin_pairing(replacement, context(lease=None)), ErrorCode.trust_cleanup_required)
    assert h.control.calls(BackendOperation.connect) == []
    assert len(h.control.calls(BackendOperation.begin_pairing)) == 1


@pytest.mark.asyncio
async def test_pending_trust_cleanup_for_a_does_not_serialize_pairing_for_b(tmp_path):
    h = Harness(tmp_path)
    ctx = context(lease=None)
    first = await h.transport.begin_pairing(h.a, ctx)
    gate = h.control.gates[(BackendOperation.cancel_pairing, h.a.receiver_id)] = Gate()
    cancelling = asyncio.create_task(h.transport.cancel_pairing(h.a.receiver_id, first.value.challenge_id, ctx))
    await gate.entered.wait()
    second = await h.transport.begin_pairing(h.b, ctx)
    assert isinstance(second, Ok)
    assert (await h.transport.submit_pairing(second.value.challenge_id, SensitiveText("1537"), ctx)).kind == "Trusted"
    assert not cancelling.done()
    gate.release()
    assert isinstance(await cancelling, Ok)


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["target_bound_pairing", "keyring", "provisional_commit", "cancel_pairing", "revoke_pairing"])
async def test_unaffirmed_pairing_capability_has_no_backend_side_effect(tmp_path, missing):
    h = Harness(tmp_path, **{missing: False})
    assert_error(await h.transport.begin_pairing(h.a, context(lease=None)), ErrorCode.keyring_unavailable)
    assert h.control.journal.entries == []
    assert h.registry.ensure_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        ("connect", ErrorCode.cleanup_timeout),
        ("disconnect", ErrorCode.cleanup_timeout),
        ("mute", ErrorCode.stale_target),
    ],
)
async def test_replacement_during_ownership_revalidation_never_dispatches_a_mutation(
    tmp_path, operation, expected,
):
    """F-1: the process journal, not a post-reply check, must prove no dispatch."""
    h = ContractHarness(tmp_path)
    if operation == "connect":
        # The shared daemon handshake completes before the gated revalidation.
        await h.handle(h.b, ctx=context(lease=2))
        before = h.process.mutations()
        gate = h.process.gate_next_status()
        pending = asyncio.create_task(h.start(h.a))
    else:
        handle = await h.handle()
        if operation == "mute":
            assert isinstance(await h.transport.start_audio(handle, context()), Ok)
        before = h.process.mutations()
        gate = h.process.gate_next_status()
        pending = asyncio.create_task(
            h.transport.stop_stream(handle, context())
            if operation == "disconnect"
            else h.transport.set_muted(handle, True, context())
        )
    await gate.entered.wait()
    replacement = target("replacement")
    h.transport.update_target(replacement, replacement.receiver_id)
    gate.release()
    assert_error(await pending, expected)
    # Nothing new reached the process, so the replacement cannot be touched.
    assert h.process.mutations() == before
    assert [
        argv for argv in h.process.commands(operation)
        if len(argv) > 4 and argv[4] == h.a.canonical_host
    ] == []


@pytest.mark.asyncio
async def test_daemon_exit_before_admission_is_remembered_without_connect_io(tmp_path):
    h = Harness(tmp_path)
    gate = h.registry.gate = Gate()
    pending = asyncio.create_task(h.start())
    await gate.entered.wait()
    h.registry.emit("exit")
    gate.release()
    assert_error(await pending, ErrorCode.daemon_failed)
    assert h.control.calls(BackendOperation.connect) == []
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


@pytest.mark.asyncio
async def test_unaffirmed_multi_target_capability_rejects_start_without_backend_io(tmp_path):
    h = Harness(tmp_path, multi_target=False)
    assert_error(await h.start(), ErrorCode.unsupported_operation)
    assert h.control.journal.entries == []


@pytest.mark.asyncio
async def test_contradictory_mute_ack_cannot_promote_the_requested_state(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    h.control.results[BackendOperation.mute].append(Ok(value=AckReply(
        operation="mute", target=h.a.canonical_host, muted=False,
    )))
    assert_error(await h.transport.set_muted(handle, True, context()), ErrorCode.audio_mute_failed)
    assert h.events[-1].payload == MutePayload(muted=False, ok=False)
    assert h.control.muted == {}
    assert isinstance(await h.transport.set_muted(handle, True, context()), Ok)
    assert h.events[-1].payload == MutePayload(muted=True, ok=True)


def test_fence_compatibility_matches_actual_keyword_callability():
    """F-7/F-8: the helper must agree with whether the call really works.

    Enumerated rather than hand-listed: the previous two rounds each fixed one
    parameter kind and broke another, so the domain is checked wholesale. Every
    shape is built as a real method and probed with an actual
    ``request(..., dispatch_fence=...)`` call, including the mixed cases where a
    same-named positional-only or ``*args`` parameter coexists with ``**kwargs``.
    """
    from airplay_linux.transport.doubletake import _accepts_dispatch_fence

    def build(params: str):
        source = (
            "class Probe:\n"
            f"    def request(self, operation, target, payload, context{params}):\n"
            "        return True\n"
        )
        namespace: dict = {}
        exec(source, namespace)  # noqa: S102 - fixed source, no user input
        return namespace["Probe"]()

    def callable_with(instance) -> bool:
        try:
            instance.request(1, 2, 3, 4, dispatch_fence=lambda: None)
        except TypeError:
            return False
        return True

    fence_forms = [
        "",
        ", dispatch_fence=None",
        ", *, dispatch_fence=None",
        ", dispatch_fence=None, /",
        ", **dispatch_fence",
        ", *dispatch_fence",
    ]
    catchalls = ["", ", **kwargs"]
    extras = ["", ", *extra"]

    checked = 0
    for form in fence_forms:
        for catchall in catchalls:
            for extra in extras:
                # a positional-only marker must precede *args; skip invalid orders
                if "/" in form and extra:
                    continue
                params = form + extra + catchall
                try:
                    instance = build(params)
                except SyntaxError:
                    continue
                expected = callable_with(instance)
                actual = _accepts_dispatch_fence(instance)
                assert actual is expected, (
                    f"shape {params!r}: helper={actual} real call works={expected}"
                )
                checked += 1
    assert checked >= 12, checked


@pytest.mark.asyncio
async def test_desktop_capture_adopts_the_reported_connector(tmp_path):
    """Mirror carries no requested source: the captured monitor is the answer."""
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    reported = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))

    result = await h.transport.start_stream(
        h.a, None, AudioPolicy(enabled=False), context(),
    )

    assert isinstance(result, Ok), result
    assert result.value.source_connector == "DP-1"
    # No local acquisition: there is no lease to verify for a desktop capture.
    assert h.capture.journal.calls("capture.verify") == []
    ready = next(event for event in h.events if event.kind is TransportEventKind.ready)
    assert isinstance(ready.payload, SourceVerificationPayload)
    assert ready.payload.connector == "DP-1"


@pytest.mark.asyncio
async def test_desktop_capture_still_refuses_a_non_physical_output(tmp_path):
    h = Harness(
        tmp_path, source_verifier=_production_source_verifier(),
        physical_source=True, source_reporting_complete=True,
    )
    window = BackendSource(type=2, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_source_status(h.a, window))

    result = await h.transport.start_stream(
        h.a, None, AudioPolicy(enabled=False), context(),
    )

    assert_error(result, ErrorCode.unsupported_source)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


@pytest.mark.asyncio
async def test_desktop_capture_waits_through_the_permission_prompt(tmp_path):
    """A connecting stream without a source is the portal prompt, not a failure."""
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    reported = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    # The prompt: a matching stream that has not been given a source yet.
    for _ in range(4):
        h.control.results[BackendOperation.status].append(_source_status(h.a, None, "connecting"))
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))

    pending = asyncio.create_task(
        h.transport.start_stream(h.a, None, AudioPolicy(enabled=False), context())
    )
    await _drain_transport()
    # Far past the connect budget: a human is still answering the prompt.
    h.scheduler.advance(120.0)
    await _drain_transport()
    assert not pending.done()

    for _ in range(40):
        if pending.done():
            break
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()
    assert pending.done(), "the waiting start never resolved"
    result = await pending

    assert isinstance(result, Ok), result
    assert result.value.source_connector == "DP-1"


@pytest.mark.asyncio
async def test_desktop_capture_handshake_expires_after_the_source_appears(tmp_path):
    """Once capture is prepared, only the handshake is left to wait for."""
    h = Harness(
        tmp_path, source_verifier=_production_source_verifier(),
        physical_source=True, source_reporting_complete=True,
    )
    reported = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    for _ in range(8):
        h.control.results[BackendOperation.status].append(
            _source_status(h.a, reported, "connecting")
        )

    pending = asyncio.create_task(
        h.transport.start_stream(h.a, None, AudioPolicy(enabled=False), context())
    )
    await _drain_transport()
    h.scheduler.advance(CONNECT_STREAMING_TIMEOUT)
    await _drain_transport()
    result = await pending

    assert_error(result, ErrorCode.unsupported_source)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1


@pytest.mark.asyncio
async def test_desktop_capture_without_a_stream_expires_the_connect_budget(tmp_path):
    """No stream for the target means no prompt is pending: refuse, do not hang."""
    h = Harness(
        tmp_path, source_verifier=_production_source_verifier(),
        physical_source=True, source_reporting_complete=True,
    )
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)

    pending = asyncio.create_task(
        h.transport.start_stream(h.a, None, AudioPolicy(enabled=False), context())
    )
    await _drain_transport()
    assert not pending.done()
    h.scheduler.advance(CONNECT_STREAMING_TIMEOUT)
    await _drain_transport()
    result = await pending

    assert_error(result, ErrorCode.unsupported_source)


@pytest.mark.asyncio
async def test_a_transient_status_timeout_does_not_abort_the_permission_wait(tmp_path):
    """The backend can miss a status read while it waits on the portal prompt."""
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        physical_source=True, source_reporting_complete=True,
    )
    reported = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(
        Err(error=diagnostic(ErrorCode.cleanup_timeout))
    )
    h.control.results[BackendOperation.status].append(_source_status(h.a, None, "connecting"))
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))
    h.control.results[BackendOperation.status].append(_source_status(h.a, reported))

    pending = asyncio.create_task(
        h.transport.start_stream(h.a, None, AudioPolicy(enabled=False), context())
    )
    for _ in range(20):
        if pending.done():
            break
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()
    assert pending.done(), "a single unanswered status read must not end the wait"
    result = await pending

    assert isinstance(result, Ok), result
    assert result.value.source_connector == "DP-1"


class VolumeControl(Control):
    receipt_state = "applied"
    receipt_level = 30
    receipt_audio = True
    receipt_closed = False

    def status(self, receiver=None, **changes):
        receiver = receiver or target()
        entry = BackendStream(
            device="Receiver", target=receiver.canonical_host, state="streaming",
            has_audio=changes.get("audio", self.receipt_audio), audio_muted=False,
            volume_state=changes.get("state", self.receipt_state),
            volume=changes.get("level", self.receipt_level),
            audio_closed=changes.get("closed", self.receipt_closed),
        )
        return Ok(value=StatusReply(
            state="streaming", device="Receiver", target=receiver.canonical_host,
            has_audio=entry.has_audio, audio_muted=False, needs_credential=False,
            credential_kind=None, streams=(entry,),
        ))

    async def request(self, operation, receiver, payload, ctx, *, dispatch_fence=None):
        result = await super().request(operation, receiver, payload, ctx, dispatch_fence=dispatch_fence)
        if operation is BackendOperation.status:
            return self.status()
        if isinstance(result, Ok) and isinstance(result.value, AckReply):
            if operation is BackendOperation.volume:
                return self.status(receiver, state="applied", level=payload.level.value, closed=False)
            if operation is BackendOperation.audio_off:
                return self.status(receiver, closed=True)
        return result


@pytest.fixture
def volume_control(tmp_path):
    class VolumeHarness(Harness):
        def factory(self, record):
            control = self.controls.setdefault(record.instance_uuid, VolumeControl(record))
            control.profile_features = self.features
            return control
    return VolumeHarness(tmp_path, profile="doubletake-0.5+source", target_volume=True,
                         owned_daemon_control=True, audio_restart=False)


@pytest.fixture
async def held_volume(volume_control):
    h = volume_control
    handle = await h.handle(initial_volume=VolumeLevel(value=30))
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    gate = h.control.gates[(BackendOperation.volume, h.a.receiver_id)] = Gate()
    return h, handle, gate


@pytest.mark.asyncio
@pytest.mark.parametrize("state,level,audio,closed", [
    ("applied", 30, True, False), ("applied", 0, True, False),
    ("refused", None, False, False), ("pending", 30, False, False),
    (None, None, False, False), ("unrequested", None, True, False),
    ("applied", 30, False, False), ("applied", 30, True, True),
])
async def test_volume_startup_receipt_uses_existing_status_read(volume_control, state, level, audio, closed):
    h = volume_control
    handle = await h.handle(initial_volume=VolumeLevel(value=30))
    h.control.receipt_state, h.control.receipt_level = state, level
    h.control.receipt_audio, h.control.receipt_closed = audio, closed
    before = len(h.control.calls(BackendOperation.status))
    result = await h.transport.start_audio(handle, context())
    assert len(h.control.calls(BackendOperation.status)) == before + 1
    if closed:
        assert_error(result, ErrorCode.audio_unavailable)
    else:
        assert result == Ok(value=AudioStartReceipt(audio=audio, volume_state=state, level=level))
    assert not any(e.kind is TransportEventKind.audio_recovered for e in h.events)
    stream = h.transport._streams[handle.lease_id]
    assert stream.muted is (state == "applied" and level == 0 and audio and not closed)
    if not closed:
        assert stream.volume_state == state


@pytest.mark.asyncio
@pytest.mark.parametrize("capable,enabled,level,want", [
    (True, True, 30, ("--audio", "on", "--volume", "30")),
    (True, True, 0, ("--audio", "on", "--volume", "0")),
    (True, True, None, ("--audio", "on")),
    (True, False, 30, ("--audio", "off")),
    (False, True, 30, ()), (False, False, 30, ()),
])
async def test_volume_connect_payload_is_capability_conditioned(volume_control, capable, enabled, level, want):
    h = volume_control
    h.transport._features = replace(h.features, target_volume=capable)
    h.control.profile_features = h.transport._features
    payloads = []
    original = h.control.request
    async def observe(operation, receiver, payload, ctx, *, dispatch_fence=None):
        if operation is BackendOperation.connect:
            payloads.append(payload)
        return await original(operation, receiver, payload, ctx, dispatch_fence=dispatch_fence)
    h.control.request = observe
    await h.handle(enabled=enabled, initial_volume=None if level is None else VolumeLevel(value=level))
    argv = PublishedDoubletakeProfile(socket_path=h.registry.record.socket_path,
                                      features=h.transport._features).try_argv(
        BackendOperation.connect, h.a, payloads[0])
    assert argv == Ok(value=ProfileCommand(
        argv=("doubletake-ctl", "-socket", h.registry.record.socket_path,
              "connect", h.a.canonical_host, *want),
    ))


@pytest.mark.asyncio
async def test_volume_invalid_input_precedes_allocation(volume_control):
    h = volume_control
    assert_error(await h.start(initial_volume=30), ErrorCode.invalid_input)
    assert not h.transport._streams and h.registry.ensure_calls == 0
    assert_error(await h.transport.set_volume(None, VolumeLevel(value=30), context()), ErrorCode.invalid_input)
    assert not h.events


@pytest.mark.asyncio
async def test_held_volume_timeout_settles_only_after_worker_and_close_bypasses_lock(held_volume):
    from airplay_linux.domain.messages import VolumePayload as EventVolume
    h, handle, gate = held_volume
    observed = []
    stream = h.transport._streams[handle.lease_id]
    h.transport.subscribe(lambda e: observed.append((e, stream.lock.locked()))
                          if e.kind is TransportEventKind.volume_result else None)
    call = asyncio.create_task(h.transport.set_volume(handle, VolumeLevel(value=0), context()))
    await gate.entered.wait()
    worker = stream.volume_task.task
    h.scheduler.advance(5)
    assert_error(await call, ErrorCode.audio_volume_failed)
    assert not worker.done() and stream.lock.locked() and not observed
    assert isinstance(await h.transport.close_audio(handle, context()), Ok)
    assert stream.audio_closed and not stream.audio_policy.enabled and not worker.done()
    gate.release()
    await worker
    await asyncio.sleep(0)
    assert worker.done() and not stream.lock.locked()
    assert [(e.payload, locked) for e, locked in observed] == [(EventVolume(level=0, ok=False), False)]
    assert observed[0][0].context == context() and observed[0][0].stream == handle
    assert not stream.muted and stream.audio is AudioState.Enabled


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["none", "handle", "target", "daemon", "trust", "session", "lease"])
async def test_volume_preflight_always_settles_original_typed_call(volume_control, change):
    h = volume_control
    handle = await h.handle(initial_volume=VolumeLevel(value=30))
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    supplied, operation = handle, context()
    if change == "handle":
        supplied = replace(handle, backend_stream_id="foreign")
    elif change == "target":
        h.admit(target("replacement"))
    elif change == "daemon":
        h.registry.emit("exit")
    elif change == "trust":
        h.fences.set(replace(h.fences.get(h.a.receiver_id), trust_generation=1))
    elif change == "session":
        operation = context(generation=2)
    elif change == "lease":
        operation = context(lease=2)
    result = await h.transport.set_volume(supplied, VolumeLevel(value=0), operation)
    await asyncio.sleep(0)
    settlements = [e for e in h.events if e.kind is TransportEventKind.volume_result]
    assert len(settlements) == 1
    assert settlements[0].stream == supplied and settlements[0].context == operation
    assert settlements[0].payload.ok is (change == "none")
    if change == "none":
        assert result == Ok(value=0)
        assert h.transport._streams[handle.lease_id].muted
    else:
        assert isinstance(result, Err) and not h.control.calls(BackendOperation.volume)


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [BackendOperation.volume, BackendOperation.audio_off])
async def test_volume_new_operations_require_original_dispatch_fence(volume_control, operation):
    h = volume_control
    handle = await h.handle(initial_volume=VolumeLevel(value=30))
    assert isinstance(await h.transport.start_audio(handle, context()), Ok)
    wrapper = _LegacyControl(h.control)
    h.transport._streams[handle.lease_id].daemon.control = wrapper
    result = (await h.transport.set_volume(handle, VolumeLevel(value=40), context())
              if operation is BackendOperation.volume else await h.transport.close_audio(handle, context()))
    assert_error(result, ErrorCode.dependency_incompatible)
    assert not wrapper.calls


@pytest.mark.asyncio
async def test_volume_close_timeout_needs_fresh_acknowledgement(volume_control):
    h = volume_control
    handle = await h.handle(initial_volume=VolumeLevel(value=30))
    gate = h.control.gates[(BackendOperation.audio_off, h.a.receiver_id)] = Gate()
    pending = asyncio.create_task(h.transport.close_audio(handle, context()))
    await gate.entered.wait()
    h.scheduler.advance(5)
    assert_error(await pending, ErrorCode.audio_volume_failed)
    gate.release()
    for _ in range(10):
        await asyncio.sleep(0)
    assert isinstance(await h.transport.close_audio(handle, context()), Ok)
    assert len(h.control.calls(BackendOperation.audio_off)) == 2


@pytest.mark.asyncio
async def test_credential_request_requires_one_exact_target_row_and_emits_end(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    matching = _pin_required_status(h.a).value
    aggregate_only = replace(matching, streams=())
    streaming = _source_status(h.a, None).value
    h.control.results[BackendOperation.status].extend([
        Ok(value=matching), Ok(value=aggregate_only), Ok(value=streaming),
    ])
    pending = asyncio.create_task(h.start())
    for _ in range(100):
        await asyncio.sleep(0)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await asyncio.sleep(0)
        if pending.done():
            break
    result = await pending

    assert isinstance(result, Ok), result
    requests = [event for event in h.events if event.kind is TransportEventKind.credential_request]
    assert [event.payload.lifecycle for event in requests] == ["live", "ended"]
    assert all(isinstance(event.payload, CredentialRequestPayload) for event in requests)
    assert requests[0].payload.request.target.canonical_host == h.a.canonical_host
    assert requests[1].payload.reason == "row_ended"
    assert requests[0].payload.request.start_operation_id == context().operation_id


@pytest.mark.asyncio
@pytest.mark.parametrize("status_factory", ["aggregate", "other", "duplicate", "untyped"])
async def test_credential_request_ignores_non_unique_or_non_typed_rows(tmp_path, status_factory):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    matching = _pin_required_status(h.a).value
    row = matching.streams[0]
    if status_factory == "aggregate":
        first = replace(matching, streams=())
    elif status_factory == "other":
        first = replace(matching, streams=(_pin_required_status(h.b).value.streams[0],))
    elif status_factory == "duplicate":
        first = replace(matching, streams=(row, row))
    else:
        first = replace(
            matching, needs_credential=False, credential_kind=None,
            streams=(replace(row, credential_kind=None),),
        )
    h.control.results[BackendOperation.status].extend([
        Ok(value=first), _source_status(h.a, None),
    ])
    pending = asyncio.create_task(h.start())

    for _ in range(100):
        await asyncio.sleep(0)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await asyncio.sleep(0)
        if pending.done():
            break
    result = await pending
    assert isinstance(result, Ok), result
    assert not any(event.kind is TransportEventKind.credential_request for event in h.events)


@pytest.mark.parametrize(("target_volume", "initial_volume"), [(False, None), (True, 30)])
@pytest.mark.asyncio
async def test_submit_credential_maps_typed_reply_and_forwards_exact_fence(
    tmp_path, target_volume, initial_volume,
):
    h = Harness(tmp_path, credential_relay=True, target_volume=target_volume)
    h.control.profile_features = h.features
    handle = await h.handle(initial_volume=(VolumeLevel(value=initial_volume) if initial_volume is not None else None))
    stream = h.transport._streams[handle.lease_id]
    h.transport._observe_credential_request(stream, _pin_required_status(h.a).value)
    seen = {}
    fence = lambda: Ok(value=None)

    async def submit(target, payload, operation, *, dispatch_fence):
        seen.update(target=target, payload=payload, context=operation, fence=dispatch_fence)
        return CredentialSubmissionReply(reply_at=3.5, accepted=False)

    h.control.submit_credential = submit
    submission_context = replace(
        context(operation_id=OperationId(UUID(int=77)), lease=None),
        transport_lease_id=handle.lease_id,
        marker_generation=1,
        owner_daemon=_original_daemon(h.registry.record),
    )
    result = await h.transport.submit_credential(
        h.a, SensitiveText("transport-submit-canary"), submission_context,
        dispatch_fence=fence,
    )

    assert result == Ok(value=Submitted(reply_at=3.5, accepted=False, post_dispatch_error=None))
    assert seen["fence"] is fence
    assert seen["target"] == h.a
    assert seen["payload"].audio == (AudioPolicy(enabled=True) if target_volume else None)
    assert seen["payload"].initial_volume == (
        VolumeLevel(value=initial_volume) if initial_volume is not None else None
    )
    assert "transport-submit-canary" not in repr((seen, result, h.control.journal.entries))
    assert h.transport._streams[handle.lease_id].credential_submission_id == submission_context.operation_id


@pytest.mark.asyncio
async def test_submit_requires_marker_generation_before_dispatch(tmp_path):
    h = Harness(tmp_path, credential_relay=True)
    handle = await h.handle()
    stream = h.transport._streams[handle.lease_id]
    h.transport._observe_credential_request(stream, _pin_required_status(h.a).value)
    calls = []

    async def submit(*args, **kwargs):
        calls.append((args, kwargs))
        return CredentialSubmissionReply(reply_at=4.0, accepted=True)

    h.control.submit_credential = submit
    missing = replace(stream.context, operation_id=OperationId(UUID(int=81)))
    result = await h.transport.submit_credential(
        h.a, SensitiveText("missing-marker-canary"), missing,
        dispatch_fence=lambda: Ok(value=None),
    )

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.stale_event
    assert calls == []
    assert stream.credential_submission_id is None


@pytest.mark.asyncio
async def test_submit_cancelled_after_admission_is_unknown_outcome(tmp_path):
    from airplay_linux.domain.relay import NoReply

    h = Harness(tmp_path, credential_relay=True)
    handle = await h.handle()
    stream = h.transport._streams[handle.lease_id]
    h.transport._observe_credential_request(stream, _pin_required_status(h.a).value)

    async def submit(*args, **kwargs):
        raise asyncio.CancelledError

    h.control.submit_credential = submit
    submission_context = replace(
        stream.context,
        operation_id=OperationId(UUID(int=78)),
        marker_generation=1,
    )
    result = await h.transport.submit_credential(
        h.a, SensitiveText("cancelled-submit-canary"), submission_context,
        dispatch_fence=lambda: Ok(value=None),
    )

    assert isinstance(result, Ok) and isinstance(result.value, NoReply)
    assert result.value.reason == "dispatch_cancelled"
    assert stream.credential_submission_id == submission_context.operation_id
    assert "cancelled-submit-canary" not in repr((result, h.control.journal.entries))


@pytest.mark.asyncio
async def test_credential_request_rejects_a_normalized_alternative_address(tmp_path):
    h = Harness(tmp_path)
    receiver = replace(h.a, canonical_host="Living-Room.local.")
    h.admit(receiver)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=receiver.canonical_host, state="connecting",
    )))
    h.control.connected.add(receiver.receiver_id)
    alias_status = replace(
        _pin_required_status(receiver).value,
        streams=(replace(
            _pin_required_status(receiver).value.streams[0],
            target="living-room.local",
        ),),
    )
    h.control.results[BackendOperation.status].extend([
        Ok(value=alias_status), _source_status(receiver, None),
    ])

    pending = asyncio.create_task(h.start(receiver=receiver))
    for _ in range(100):
        await asyncio.sleep(0)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await asyncio.sleep(0)
        if pending.done():
            break

    result = await pending

    assert isinstance(result, Ok), result
    assert not any(event.kind is TransportEventKind.credential_request for event in h.events)


@pytest.mark.asyncio
async def test_read_credential_status_uses_marker_bound_daemon_after_handle_retirement(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    original = h.registry.record
    expected = _source_status(h.a, None)
    h.control.results[BackendOperation.status].append(expected)
    h.transport._drop(h.transport._streams[handle.lease_id])
    h.registry.record = daemon(10)
    replacement = h.factory(h.registry.record)
    owner = _original_daemon(original)

    async def authenticate_exact_identity(identity):
        assert identity == owner
        return Ok(value=original)

    h.registry.authenticate_exact_identity = authenticate_exact_identity
    operation = replace(
        context(lease=None),
        transport_lease_id=handle.lease_id,
        marker_generation=4,
        owner_daemon=owner,
    )

    result = await h.transport.read_credential_status(h.a, operation)

    assert result == expected
    assert len(h.control.calls(BackendOperation.status)) == 1
    assert not replacement.calls(BackendOperation.status)


@pytest.mark.asyncio
async def test_read_credential_status_rejects_a_mismatched_marker_daemon(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    original = h.registry.record
    h.transport._drop(h.transport._streams[handle.lease_id])
    operation = replace(
        context(lease=None),
        transport_lease_id=handle.lease_id,
        marker_generation=4,
        owner_daemon=_original_daemon(
            original, socket_path="/run/private/replacement/daemon.sock",
        ),
    )

    result = await h.transport.read_credential_status(h.a, operation)

    assert isinstance(result, Err)
    assert h.control.calls(BackendOperation.status) == []


@pytest.mark.asyncio
async def test_read_credential_status_refuses_a_dispatched_read_without_marker_context(tmp_path):
    h = Harness(tmp_path, credential_relay=True)
    handle = await h.handle()
    stream = h.transport._streams[handle.lease_id]
    h.transport._observe_credential_request(stream, _pin_required_status(h.a).value)
    submission_context = replace(
        stream.context, operation_id=OperationId(UUID(int=79)), marker_generation=4,
    )

    # The stream remembers the marker generation at submit admission. A later
    # status read cannot silently omit the marker-bound owner context.
    async def submit(target, payload, operation, *, dispatch_fence):
        return CredentialSubmissionReply(reply_at=4.0, accepted=True)

    h.control.submit_credential = submit
    await h.transport.submit_credential(
        h.a, SensitiveText("status-owner-canary"), submission_context,
        dispatch_fence=lambda: Ok(value=None),
    )
    missing = replace(submission_context, marker_generation=None, owner_daemon=None)
    before = len(h.control.calls(BackendOperation.status))
    result = await h.transport.read_credential_status(h.a, missing)

    assert isinstance(result, Err)
    assert len(h.control.calls(BackendOperation.status)) == before


@pytest.mark.asyncio
async def test_dismiss_credential_prompt_resumes_its_start_readiness_budget(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    pending = asyncio.create_task(h.start())
    try:
        await _drain_transport()
        event = next(event for event in h.events if event.kind is TransportEventKind.credential_request)
        stream = h.transport._streams[event.context.transport_lease_id]
        h.scheduler.advance(12.5)
        await _drain_transport()
        assert not pending.done()

        dismissed = h.transport.dismiss_credential_prompt(h.a, stream.context)

        assert dismissed is None
        assert stream.readiness_paused_at is None
        assert stream.readiness_pause_total == pytest.approx(
            h.clock.now() - event.payload.request.observed_at,
        )
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_submit_resumes_its_start_readiness_budget_before_reply(tmp_path):
    h = Harness(tmp_path, credential_relay=True)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    pending = asyncio.create_task(h.start())
    submission = None
    gate = Gate()
    try:
        await _drain_transport()
        event = next(event for event in h.events if event.kind is TransportEventKind.credential_request)
        stream = h.transport._streams[event.context.transport_lease_id]

        async def submit(target, payload, operation, *, dispatch_fence):
            return await gate.wait()

        h.control.submit_credential = submit
        submission_context = replace(
            stream.context, operation_id=OperationId(UUID(int=80)), marker_generation=1,
        )
        submission = asyncio.create_task(h.transport.submit_credential(
            h.a, SensitiveText("submit-resume-canary"), submission_context,
            dispatch_fence=lambda: Ok(value=None),
        ))
        await gate.entered.wait()
        assert stream.readiness_paused_at is None
        assert stream.readiness_pause_total == pytest.approx(
            h.clock.now() - event.payload.request.observed_at,
        )
    finally:
        gate.release(Ok(value=CredentialSubmissionReply(reply_at=h.clock.now(), accepted=True)))
        if submission is not None:
            await asyncio.gather(submission, return_exceptions=True)
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_stop_pending_start_transfers_one_exact_handle_without_canceling_submission(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    status_gate = None
    def hold_after_request(event):
        nonlocal status_gate
        if event.kind is TransportEventKind.credential_request and event.payload.lifecycle == "live":
            status_gate = h.control.gates[(BackendOperation.status, None)] = Gate()
    h.transport.subscribe(hold_after_request)
    pending = asyncio.create_task(h.start())
    for _ in range(30):
        await asyncio.sleep(0)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await asyncio.sleep(0)
        if any(event.kind is TransportEventKind.credential_request for event in h.events):
            break
    request = next(event for event in h.events if event.kind is TransportEventKind.credential_request)
    stream = h.transport._streams[request.context.transport_lease_id]
    from airplay_linux.domain.messages import Stop
    from airplay_linux.session.engine import Route
    from airplay_linux.session.testing import SessionRig

    stop_contexts = []

    def handlers(_deps):
        def cleanup(ctx, message):
            ctx.apply(
                online=True, target=h.a,
                session_generation=stream.context.session_generation,
                trust_generation=stream.context.trust_generation or 0,
            )
            stop_contexts.append(ctx.supersede("stop"))
            return True
        return {Route.cleanup: cleanup}

    rig = SessionRig(handlers)
    rig.discovery.add_target(h.a)
    await rig.manager.dispatch(Stop(receiver_id=h.a.receiver_id))
    stop_context = stop_contexts[0]
    h.fences.set(rig.fences.get(h.a.receiver_id))
    owner = PendingStartCleanupOwner(
        receiver_id=h.a.receiver_id, target=h.a,
        start_operation_id=stream.context.operation_id,
        endpoint_fingerprint=h.a.endpoint_fingerprint,
        endpoint_generation=h.a.endpoint_generation,
        session_generation=stream.context.session_generation,
        trust_generation=stream.context.trust_generation or 0,
        owner_lease=stream.lease,
        daemon_instance_uuid=stream.daemon.record.instance_uuid,
        stop_operation_id=stop_context.operation_id,
        credential_submission_id=None, marker_generation=None,
    )

    transferred = await h.transport.stop_pending_start(owner, stop_context)
    assert isinstance(transferred, Ok), transferred
    duplicate = await h.transport.stop_pending_start(owner, stop_context)
    if status_gate is not None:
        status_gate.release()
    start_result = await pending

    assert isinstance(transferred, Ok), transferred
    assert transferred.value == stream.handle
    assert isinstance(duplicate, Err)
    assert duplicate.error.code is ErrorCode.stale_event
    assert isinstance(start_result, Err)
    assert start_result.error.code is ErrorCode.stale_event
    assert not h.control.calls(BackendOperation.submit_pairing)


@pytest.mark.asyncio
async def test_pin_ack_polls_exact_row_instead_of_refusing_start(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="pin_required",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    pending = asyncio.create_task(h.start())
    try:
        await _drain_transport()
        assert any(event.kind is TransportEventKind.credential_request for event in h.events)
        assert not pending.done()
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_source_verification_ignores_aggregate_credential_state(tmp_path):
    verifier = SourceVerifier()
    h = Harness(tmp_path, source_verifier=verifier, source_reporting_complete=True)
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    status = _source_status(h.a, source).value
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        status, state="pin_required", needs_credential=True, credential_kind="pin",
    )))
    result = await h.start()
    assert isinstance(result, Ok), result
    assert len(verifier.calls) == 1


@pytest.mark.asyncio
async def test_live_request_suspends_permission_and_source_handshake_deadlines(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    status = _pin_required_status(h.a).value
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    status = replace(status, streams=(replace(status.streams[0], source=source),))
    h.control.results[BackendOperation.status].extend([Ok(value=status)] * 5)
    pending = asyncio.create_task(h.start())
    try:
        await _drain_transport()
        assert any(event.kind is TransportEventKind.credential_request for event in h.events)
        h.scheduler.advance(PERMISSION_WAIT_TIMEOUT + 1)
        await _drain_transport()
        assert not pending.done()
        assert not h.control.calls(BackendOperation.disconnect)
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_permission_budget_resumes_with_original_remaining_time_after_row_ends(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    h.control.results[BackendOperation.status].extend([_source_status(h.a, None, "connecting")] * 3)
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        _pin_required_status(h.a).value, streams=(),
    )))
    pending = asyncio.create_task(h.start())
    try:
        await _drain_transport()
        h.scheduler.advance(PERMISSION_WAIT_TIMEOUT + 10)
        await _drain_transport()
        requests = [event for event in h.events if event.kind is TransportEventKind.credential_request]
        assert [event.payload.lifecycle for event in requests] == ["live", "ended"]
        assert not pending.done()
        h.scheduler.advance(PERMISSION_WAIT_TIMEOUT - 0.1)
        await _drain_transport()
        assert not pending.done()
        h.scheduler.advance(0.1)
        await _drain_transport()
        assert_error(await pending, ErrorCode.unsupported_source)
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", ["connecting", "different_kind", "duplicate"])
async def test_pre_submit_request_ends_when_matching_typed_row_changes(tmp_path, replacement):
    h = Harness(tmp_path)
    handle = await h.handle()
    stream = h.transport._streams[handle.lease_id]
    status = _pin_required_status(h.a).value
    h.transport._observe_credential_request(stream, status)
    row = status.streams[0]
    if replacement == "connecting":
        rows = (replace(row, state="connecting", credential_kind=None),)
    elif replacement == "different_kind":
        rows = (replace(row, credential_kind="password"),)
    else:
        rows = (row, row)
    h.transport._observe_credential_request(stream, replace(status, streams=rows))
    events = [event for event in h.events if event.kind is TransportEventKind.credential_request]
    assert [event.payload.lifecycle for event in events[:2]] == ["live", "ended"]
    assert events[1].payload.reason == "row_ended"
    if replacement == "different_kind":
        assert [event.payload.lifecycle for event in events] == ["live", "ended", "live"]
        assert events[-1].payload.request.credential_kind == "password"
    else:
        assert len(events) == 2


@pytest.mark.asyncio
async def test_recovery_status_does_not_admit_replacement_daemon_after_handle_retirement(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    h.transport._drop(h.transport._streams[handle.lease_id])
    h.registry.record = daemon(10)
    replacement = h.factory(h.registry.record)
    replacement.results[BackendOperation.status].append(_source_status(h.a, None))
    operation = replace(context(), transport_lease_id=handle.lease_id)
    result = await h.transport.read_credential_status(h.a, operation)
    assert isinstance(result, Err)
    assert not replacement.calls(BackendOperation.status)


@pytest.mark.asyncio
async def test_ordinary_disconnect_does_not_release_active_target(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    h.control.results[BackendOperation.disconnect].append(Ok(value=AckReply(
        operation="disconnect", target=h.a.canonical_host, state="streaming",
    )))
    h.control.results[BackendOperation.status].append(_source_status(h.a, None))
    result = await h.transport.stop_stream(handle, context())
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.cleanup_timeout
    assert handle.lease_id in h.transport._streams


@pytest.mark.asyncio
async def test_unready_virtual_disconnect_requires_exact_target_absence_after_complete_reply(tmp_path):
    h = Harness(tmp_path)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    handle = await h.handle(source=virtual_handle().source)
    assert h.transport._streams[handle.lease_id].ready is False

    h.control.results[BackendOperation.disconnect].append(Ok(value=AckReply(
        operation="disconnect", target=h.a.canonical_host, state=None,
    )))
    h.control.results[BackendOperation.status].append(_source_status(h.a, None))

    result = await h.transport.stop_stream(handle, context())

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.cleanup_timeout
    assert len(h.control.calls(BackendOperation.status)) == 1
    assert handle.lease_id in h.transport._streams


@pytest.mark.asyncio
async def test_dispatched_handoff_preserves_command_status_and_exact_target_cleanup(tmp_path):
    from airplay_linux.transport.doubletake import CONTROL_TIMEOUT

    h = Harness(tmp_path, credential_relay=True)
    other_handle = await h.handle(h.b, ctx=context(lease=2))
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    readiness_gate = Gate()
    h.transport.subscribe(lambda event: h.control.gates.__setitem__(
        (BackendOperation.status, None), readiness_gate,
    ) if event.kind is TransportEventKind.credential_request else None)
    start = asyncio.create_task(h.start())
    submission = None
    status_read = None
    try:
        await _drain_transport()
        event = next(event for event in h.events if event.kind is TransportEventKind.credential_request)
        stream = h.transport._streams[event.context.transport_lease_id]
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()
        assert readiness_gate.entered.is_set()
        status_gate = Gate()
        command_entered = asyncio.Event()
        loop = asyncio.get_running_loop()
        command_deadline = loop.create_future()
        observations = {}

        async def submit(target, payload, operation, *, dispatch_fence):
            command_entered.set()
            observations["submission_task"] = asyncio.current_task()
            scheduled = h.scheduler.call_at(
                h.clock.now() + CONTROL_TIMEOUT,
                lambda: command_deadline.set_result(None),
            )
            observations["deadline_handle"] = scheduled
            try:
                await command_deadline
                return CredentialSubmissionReply(reply_at=h.clock.now(), accepted=True)
            finally:
                scheduled.cancel()

        h.control.submit_credential = submit
        submission_context = replace(
            stream.context,
            operation_id=OperationId(UUID(int=94)),
            marker_generation=1,
            owner_daemon=_original_daemon(h.registry.record),
        )
        submission = asyncio.create_task(h.transport.submit_credential(
            h.a, SensitiveText("dispatched-handoff-f10-canary"), submission_context,
            dispatch_fence=lambda: Ok(value=None),
        ))
        await command_entered.wait()
        command_deadline_handle = observations["deadline_handle"]
        h.control.gates[(BackendOperation.status, None)] = status_gate
        status_read = asyncio.create_task(h.transport.read_credential_status(h.a, submission_context))
        await status_gate.entered.wait()
        h.scheduler.advance(2.0)
        stop_context = replace(
            context(operation_id=OperationId(UUID(int=95))),
            session_generation=stream.context.session_generation + 1,
            trust_generation=(stream.context.trust_generation or 0) + 1,
        )
        h.fences.set(replace(
            h.fences.get(h.a.receiver_id),
            session_generation=stop_context.session_generation,
            trust_generation=stop_context.trust_generation,
        ))
        owner = PendingStartCleanupOwner(
            receiver_id=h.a.receiver_id, target=h.a,
            start_operation_id=stream.context.operation_id,
            endpoint_fingerprint=h.a.endpoint_fingerprint,
            endpoint_generation=h.a.endpoint_generation,
            session_generation=stream.context.session_generation,
            trust_generation=stream.context.trust_generation or 0,
            owner_lease=stream.lease, daemon_instance_uuid=stream.daemon.record.instance_uuid,
            stop_operation_id=stop_context.operation_id,
            credential_submission_id=submission_context.operation_id, marker_generation=1,
        )
        transferred = await asyncio.wait_for(
            h.transport.stop_pending_start(owner, stop_context), timeout=1.0,
        )
        assert isinstance(transferred, Ok)
        assert not stream.lock.locked()
        assert observations["submission_task"] is submission
        assert observations["deadline_handle"] is command_deadline_handle
        assert not command_deadline_handle.cancelled
        assert isinstance(await h.transport.stop_pending_start(owner, stop_context), Err)
        assert isinstance(await start, Err)
        assert not submission.done() and not status_read.done()
        h.scheduler.advance(CONTROL_TIMEOUT - 2.0)
        await _drain_transport()
        submission_result = await asyncio.wait_for(submission, timeout=1.0)
        assert isinstance(submission_result, Ok)
        assert isinstance(submission_result.value, Submitted)
        assert not status_read.done()
        connecting = _source_status(h.a, None, "connecting")
        status_gate.release(connecting)
        assert await status_read == connecting
        h.control.results[BackendOperation.status].append(_pin_required_status(h.b))
        assert isinstance(await h.transport.stop_stream(transferred.value, stop_context), Ok)
        assert h.control.connected == {h.b.receiver_id}
        assert h.transport._streams[other_handle.lease_id].handle == other_handle
        disconnects = h.control.calls(BackendOperation.disconnect)
        assert len(disconnects) == 1
        assert disconnects[0]["target"]["canonical_host"] == h.a.canonical_host
        assert "dispatched-handoff-f10-canary" not in repr((h.events, h.control.journal.entries))
    finally:
        for task in (start, submission, status_read):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(*(task for task in (start, submission, status_read) if task is not None), return_exceptions=True)


@pytest.mark.asyncio
async def test_handoff_rejects_stale_marker_generation_before_signalling(tmp_path):
    h = Harness(tmp_path, credential_relay=True)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    h.transport.subscribe(lambda event: h.control.gates.__setitem__(
        (BackendOperation.status, None), Gate(),
    ) if event.kind is TransportEventKind.credential_request else None)
    pending = asyncio.create_task(h.start())
    submit_gate = Gate()

    async def submit(target, payload, operation, *, dispatch_fence):
        await submit_gate.wait()
        return CredentialSubmissionReply(reply_at=1.0, accepted=True)

    h.control.submit_credential = submit
    submission = None
    try:
        await _drain_transport()
        event = next(event for event in h.events if event.kind is TransportEventKind.credential_request)
        stream = h.transport._streams[event.context.transport_lease_id]
        submit_context = replace(
            stream.context,
            operation_id=OperationId(UUID(int=92)),
            marker_generation=1,
            owner_daemon=_original_daemon(h.registry.record),
        )
        submission = asyncio.create_task(h.transport.submit_credential(
            h.a, SensitiveText("stale-marker-generation-f4-canary"), submit_context,
            dispatch_fence=lambda: Ok(value=None),
        ))
        await submit_gate.entered.wait()
        stop_context = replace(
            context(operation_id=OperationId(UUID(int=93))),
            session_generation=stream.context.session_generation + 1,
            trust_generation=(stream.context.trust_generation or 0) + 1,
        )
        h.fences.set(replace(
            h.fences.get(h.a.receiver_id),
            session_generation=stop_context.session_generation,
            trust_generation=stop_context.trust_generation,
        ))
        owner = PendingStartCleanupOwner(
            receiver_id=h.a.receiver_id, target=h.a,
            start_operation_id=stream.context.operation_id,
            endpoint_fingerprint=h.a.endpoint_fingerprint,
            endpoint_generation=h.a.endpoint_generation,
            session_generation=stream.context.session_generation,
            trust_generation=stream.context.trust_generation or 0,
            owner_lease=stream.lease, daemon_instance_uuid=stream.daemon.record.instance_uuid,
            stop_operation_id=stop_context.operation_id,
            credential_submission_id=submit_context.operation_id, marker_generation=999,
        )
        result = await h.transport.stop_pending_start(owner, stop_context)
        assert isinstance(result, Err)
        assert not stream.readiness_stop.is_set()
    finally:
        submit_gate.release()
        if submission is not None:
            await asyncio.gather(submission, return_exceptions=True)
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["exception", "unknown_result"])
async def test_unclassified_submit_completion_keeps_unknown_outcome(tmp_path, failure):
    from airplay_linux.domain.relay import NoReply

    h = Harness(tmp_path, credential_relay=True)
    handle = await h.handle()
    dispatched = []

    async def submit(target, payload, operation, *, dispatch_fence):
        dispatched.append(True)
        if failure == "exception":
            raise RuntimeError("credential-unknown-outcome-canary")
        return object()

    h.control.submit_credential = submit
    operation = replace(
        context(operation_id=OperationId(UUID(int=91))),
        transport_lease_id=handle.lease_id,
        marker_generation=1,
        owner_daemon=_original_daemon(h.registry.record),
    )
    stream = h.transport._streams[handle.lease_id]
    h.transport._observe_credential_request(stream, _pin_required_status(h.a).value)
    result = await h.transport.submit_credential(
        h.a, SensitiveText("credential-unknown-outcome-canary"), operation,
        dispatch_fence=lambda: Ok(value=None),
    )
    assert dispatched == [True]
    assert isinstance(result, Ok) and isinstance(result.value, NoReply)
    assert result.value.reason == "incomplete_reply"
    assert "credential-unknown-outcome-canary" not in repr(result)


@pytest.mark.asyncio
async def test_recovery_status_resolves_fresh_exact_marker_daemon_and_rejects_launch_mismatch(tmp_path):
    h = Harness(tmp_path)
    handle = await h.handle()
    original = h.registry.record
    h.control.results[BackendOperation.status].append(_source_status(h.a, None))
    h.transport._drop(h.transport._streams[handle.lease_id])
    h.transport._daemons.clear()
    accepted_launch = UUID(int=501)

    async def authenticate_exact_identity(identity):
        if identity.launch_uuid != accepted_launch:
            return Err(error=diagnostic(ErrorCode.stale_event))
        return Ok(value=original)

    h.registry.authenticate_exact_identity = authenticate_exact_identity
    owner = replace(_original_daemon(original), launch_uuid=accepted_launch)
    operation = replace(
        context(lease=None),
        transport_lease_id=handle.lease_id,
        marker_generation=4,
        owner_daemon=owner,
    )

    result = await h.transport.read_credential_status(h.a, operation)

    assert result == _source_status(h.a, None)
    assert len(h.control.calls(BackendOperation.status)) == 1

    mismatched = replace(owner, launch_uuid=UUID(int=502))
    refused = await h.transport.read_credential_status(
        h.a, replace(operation, owner_daemon=mismatched),
    )

    assert isinstance(refused, Err)
    assert refused.error.code is ErrorCode.stale_event
    assert len(h.control.calls(BackendOperation.status)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("reply", [
    Ok(value=AckReply(operation="disconnect", target="192.0.2.10", state=None)),
    Err(error=diagnostic(ErrorCode.receiver_rejected)),
])
async def test_disconnect_requires_exact_target_absence_after_complete_reply(tmp_path, reply):
    h = Harness(tmp_path)
    handle = await h.handle()
    h.control.results[BackendOperation.disconnect].append(reply)
    h.control.results[BackendOperation.status].append(
        _source_status(h.a if isinstance(reply, Ok) else h.b, None),
    )

    result = await h.transport.stop_stream(handle, context())

    if isinstance(reply, Ok):
        assert isinstance(result, Err)
        assert result.error.code is ErrorCode.cleanup_timeout
        assert handle.lease_id in h.transport._streams
    else:
        assert result == Ok(value=None)
        assert handle.lease_id not in h.transport._streams
    assert len(h.control.calls(BackendOperation.status)) == 1


@pytest.mark.asyncio
async def test_pending_handoff_interrupts_source_verification_before_ready(tmp_path):
    class BlockingVerifier:
        def __init__(self):
            self.entered = asyncio.Event()
            self.release = asyncio.Event()

        async def verify(self, requested, reported):
            self.entered.set()
            await self.release.wait()
            return Ok(value=None)

    verifier = BlockingVerifier()
    h = Harness(
        tmp_path, source_verifier=verifier,
        credential_relay=True, source_reporting_complete=True,
    )
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="connecting",
    )))
    h.control.connected.add(h.a.receiver_id)
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))
    pending = asyncio.create_task(h.start())
    submission = None
    try:
        await _drain_transport()
        event = next(event for event in h.events if event.kind is TransportEventKind.credential_request)
        stream = h.transport._streams[event.context.transport_lease_id]

        async def submit(*args, **kwargs):
            await asyncio.Event().wait()

        h.control.submit_credential = submit
        submission_context = replace(
            stream.context,
            operation_id=OperationId(UUID(int=601)),
            marker_generation=1,
        )
        submission = asyncio.create_task(h.transport.submit_credential(
            h.a, SensitiveText("source-verification-handoff-canary"), submission_context,
            dispatch_fence=lambda: Ok(value=None),
        ))
        await asyncio.sleep(0)
        h.control.results[BackendOperation.status].extend([
            _source_status(h.a, source), _source_status(h.a, source),
        ])
        for _ in range(20):
            await asyncio.sleep(0)
            h.scheduler.advance(SOURCE_POLL_INTERVAL)
            await asyncio.sleep(0)
            if verifier.entered.is_set():
                break
        assert verifier.entered.is_set(), (
            len(h.control.calls(BackendOperation.status)),
            h.events,
            pending.done(),
        )
        stop_context = replace(
            stream.context,
            operation_id=OperationId(UUID(int=602)),
            session_generation=stream.context.session_generation + 1,
            trust_generation=(stream.context.trust_generation or 0) + 1,
        )
        h.fences.set(replace(
            h.fences.get(h.a.receiver_id),
            session_generation=stop_context.session_generation,
            trust_generation=stop_context.trust_generation,
        ))
        owner = PendingStartCleanupOwner(
            receiver_id=h.a.receiver_id, target=h.a,
            start_operation_id=stream.context.operation_id,
            endpoint_fingerprint=h.a.endpoint_fingerprint,
            endpoint_generation=h.a.endpoint_generation,
            session_generation=stream.context.session_generation,
            trust_generation=stream.context.trust_generation or 0,
            owner_lease=stream.lease, daemon_instance_uuid=stream.daemon.record.instance_uuid,
            stop_operation_id=stop_context.operation_id,
            credential_submission_id=submission_context.operation_id, marker_generation=1,
        )
        transferred = await asyncio.wait_for(
            h.transport.stop_pending_start(owner, stop_context), timeout=1.0,
        )

        assert isinstance(transferred, Ok), transferred
        assert pending.done()
        assert isinstance(await pending, Err)
        assert not any(event.kind is TransportEventKind.ready for event in h.events)
    finally:
        verifier.release.set()
        if submission is not None:
            submission.cancel()
            await asyncio.gather(submission, return_exceptions=True)
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_streaming_ack_requires_exact_target_status_before_readiness(tmp_path):
    h = Harness(tmp_path, credential_relay=True)
    h.control.results[BackendOperation.connect].append(Ok(value=AckReply(
        operation="connect", target=h.a.canonical_host, state="streaming",
    )))
    h.control.connected.add(h.a.receiver_id)
    h.control.results[BackendOperation.status].append(_pin_required_status(h.a))

    pending = asyncio.create_task(h.start())
    try:
        await _drain_transport()
        assert not pending.done()
        assert any(event.kind is TransportEventKind.credential_request for event in h.events)
        assert len(h.control.calls(BackendOperation.status)) == 1
    finally:
        pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_marker_generation_can_advance_for_the_same_dispatched_submission(tmp_path):
    from airplay_linux.backend.contract import CredentialDispatchFailure
    from airplay_linux.domain.relay import NoReply

    h = Harness(tmp_path, credential_relay=True)
    h.control.results[BackendOperation.status].append(_source_status(h.a, None))
    handle = await h.handle()
    stream = h.transport._streams[handle.lease_id]
    h.transport._observe_credential_request(stream, _pin_required_status(h.a).value)
    submission_context = replace(
        stream.context,
        operation_id=OperationId(UUID(int=701)),
        marker_generation=1,
    )

    async def submit(*args, **kwargs):
        return CredentialDispatchFailure(
            error=diagnostic(ErrorCode.cleanup_timeout),
            dispatch_state="uncertain", reason="command_timeout",
        )

    h.control.submit_credential = submit
    result = await h.transport.submit_credential(
        h.a, SensitiveText("marker-advance-canary"), submission_context,
        dispatch_fence=lambda: Ok(value=None),
    )
    assert isinstance(result, Ok) and isinstance(result.value, NoReply)
    assert stream.credential_marker_generation == 1

    advanced = await h.transport.record_credential_marker_generation(
        h.a, submission_context, submission_id=submission_context.operation_id,
        expected_generation=2, previous_generation=1,
    )

    assert advanced == Ok(value=None)
    assert stream.credential_marker_generation == 2

    rejected = await h.transport.record_credential_marker_generation(
        h.a, submission_context, submission_id=submission_context.operation_id,
        expected_generation=3, previous_generation=1,
    )
    assert isinstance(rejected, Err)
    assert rejected.error.code is ErrorCode.stale_event


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["status", "verifier"])
@pytest.mark.parametrize("expiry", ["scheduler", "late_reply"])
async def test_capped_readiness_and_source_share_one_absolute_deadline(tmp_path, blocked, expiry):
    gate = Gate()

    class WaitingVerifier(SourceVerifier):
        async def verify(self, requested, reported):
            await gate.wait()
            return await super().verify(requested, reported)

    verifier = WaitingVerifier() if blocked == "verifier" else SourceVerifier()
    h = resolution_harness(tmp_path, source_verifier=verifier)
    ctx = context()
    h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id),
    )))
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    await _drain_transport()
    assert not pending.done()
    stream = h.transport._streams[ctx.transport_lease_id]
    deadline = stream.verification_deadline
    assert deadline == 20.0 + SOURCE_TIMEOUT
    final = Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    ))
    h.control.results[BackendOperation.status].append(final)
    if blocked == "status":
        h.control.gates[(BackendOperation.status, None)] = gate
    h.scheduler.advance(4.8)
    await _drain_transport()
    assert gate.entered.is_set() and not pending.done()
    assert stream.verification_deadline == deadline
    if expiry == "scheduler":
        h.scheduler.advance(deadline - h.clock.now())
    else:
        h.clock.advance(deadline - h.clock.now())
        gate.release(final if blocked == "status" else None)
    await _drain_transport()
    assert pending.done()
    assert_error(await pending, ErrorCode.unsupported_mode)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.transport._streams == {}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["poll", "status", "verifier"])
async def test_capped_verification_actual_deadline_survives_stationary_clock(tmp_path, blocked):
    cancelled = asyncio.Event()

    class LateGate(Gate):
        async def wait(self):
            try:
                return await super().wait()
            except asyncio.CancelledError:
                cancelled.set()
                return await self.result.wait()

    gate = LateGate()
    source_verifier = _production_source_verifier()

    class WaitingVerifier:
        async def verify(self, requested, reported):
            await gate.wait()
            return await source_verifier.verify(requested, reported)

    h = resolution_harness(
        tmp_path, source_verifier=WaitingVerifier() if blocked == "verifier" else source_verifier,
    )
    ctx = context()
    incomplete = Ok(value=resolution_status(h.a, "streaming", str(ctx.operation_id)))
    final = Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    ))
    h.control.results[BackendOperation.status].extend(
        incomplete for _ in range(200 if blocked == "poll" else 10)
    )
    if blocked != "poll":
        h.control.results[BackendOperation.status].append(final)
    original = h.control.request

    async def request(operation, receiver, payload, operation_context, *, dispatch_fence=None):
        if (
            blocked == "status" and operation is BackendOperation.status
            and len(h.control.calls(BackendOperation.status)) == 10
        ):
            h.control.gates[(BackendOperation.status, None)] = gate
        return await original(
            operation, receiver, payload, operation_context, dispatch_fence=dispatch_fence,
        )

    h.control.request = request
    loop = asyncio.get_running_loop()
    started_at = loop.time()
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    try:
        await _drain_transport()
        stream = h.transport._streams[ctx.transport_lease_id]
        assert stream.verification_deadline == 20.0 + SOURCE_TIMEOUT
        assert not pending.done()
        if blocked != "poll":
            await asyncio.wait_for(gate.entered.wait(), timeout=2.0)
        done, _ = await asyncio.wait(
            (pending,), timeout=max(0.0, started_at + SOURCE_TIMEOUT + 0.25 - loop.time()),
        )
        assert pending in done, "verification exceeded its cumulative actual-await budget"
        assert_error(pending.result(), ErrorCode.unsupported_mode)
        assert h.clock.now() == 20.0
        assert len(h.control.calls(BackendOperation.status)) >= 10
        if blocked != "poll":
            assert cancelled.is_set()
        assert stream.released and h.transport._streams == {}
        assert stream.source_observation is None and stream.readiness_observation is None
        disconnects = h.control.calls(BackendOperation.disconnect)
        assert len(disconnects) == 1
        assert disconnects[0]["payload"]["attempt_id"] == str(ctx.operation_id)
        assert disconnects[0]["payload"]["resolution_failure_ack"] is True
        # A read or verifier can finish after refusing cancellation. Its valid
        # result cannot publish readiness after the acquisition's own expiry.
        h.control.results[BackendOperation.status].clear()
        h.control.results[BackendOperation.status].append(final)
        gate.release(final if blocked == "status" else None)
        await _drain_transport()
        assert not stream.ready and stream.readiness_observation is None
        assert not any(event.kind is TransportEventKind.ready for event in h.events)
        assert h.scheduler.pending() == ()
    finally:
        if not gate.result.resolved:
            gate.release(final if blocked == "status" else None)
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()


@pytest.mark.asyncio
async def test_capped_readiness_rechecks_actual_expiry_before_publication(tmp_path):
    h = resolution_harness(tmp_path, source_verifier=_production_source_verifier())
    ctx = context()
    h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    )))
    gate = Gate()
    original = h.transport._claim_streaming_readiness

    async def claim(stream, observation=None):
        await gate.wait()
        return await original(stream, observation)

    h.transport._claim_streaming_readiness = claim
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    try:
        await asyncio.wait_for(gate.entered.wait(), timeout=1.0)
        await asyncio.sleep(SOURCE_TIMEOUT + 0.05)
        gate.release()
        result = await asyncio.wait_for(pending, timeout=1.0)
        assert_error(result, ErrorCode.unsupported_mode)
        assert h.clock.now() == 20.0
        assert not any(event.kind is TransportEventKind.ready for event in h.events)
        disconnects = h.control.calls(BackendOperation.disconnect)
        assert len(disconnects) == 1
        assert disconnects[0]["payload"]["attempt_id"] == str(ctx.operation_id)
        assert disconnects[0]["payload"]["resolution_failure_ack"] is True
        assert h.transport._streams == {}
        assert h.scheduler.pending() == ()
    finally:
        if not gate.result.resolved:
            gate.release()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await _drain_transport()


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["status", "verifier"])
@pytest.mark.parametrize("invalidated", [
    "target", "endpoint", "daemon_object", "daemon_instance", "session", "trust",
    "operation", "lease", "cancelled", "abandoned", "handoff",
])
async def test_capped_readiness_rechecks_every_owner_after_await(tmp_path, blocked, invalidated):
    gate = Gate()

    class WaitingVerifier(SourceVerifier):
        async def verify(self, requested, reported):
            await gate.wait()
            return await super().verify(requested, reported)

    h = resolution_harness(
        tmp_path, source_verifier=WaitingVerifier() if blocked == "verifier" else None,
    )
    ctx = context()
    report = Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    ))
    h.control.results[BackendOperation.status].append(report)
    if blocked == "status":
        h.control.gates[(BackendOperation.status, None)] = gate
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    await asyncio.wait_for(gate.entered.wait(), timeout=1.0)
    stream = h.transport._streams[ctx.transport_lease_id]
    if invalidated == "target":
        h.admit(target("replacement"))
    elif invalidated == "endpoint":
        h.admit(target(endpoint_generation=2))
    elif invalidated == "daemon_object":
        h.transport._daemons[h.registry.record.instance_uuid] = replace(stream.daemon)
    elif invalidated == "daemon_instance":
        stream.daemon.record = daemon(10)
    elif invalidated in {"session", "trust"}:
        field = "session_generation" if invalidated == "session" else "trust_generation"
        h.fences.set(replace(h.fences.get(h.a.receiver_id), **{field: 9}))
    elif invalidated == "operation":
        stream.context = replace(stream.context, operation_id=OperationId(UUID(int=999)))
    elif invalidated == "lease":
        stream.context = replace(stream.context, transport_lease_id=UUID(int=999))
    elif invalidated == "cancelled":
        pending.cancel()
        with pytest.raises(asyncio.CancelledError):
            await pending
    elif invalidated == "abandoned":
        stream.abandoned = True
    else:
        stream.handoff_requested = True
        stream.readiness_stop.set()
    gate.release(report if blocked == "status" else None)
    await _drain_transport()
    if invalidated != "cancelled":
        assert isinstance(await asyncio.wait_for(pending, timeout=1.0), Err)
    assert not stream.ready
    assert stream.source_observation is None
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


@pytest.mark.asyncio
@pytest.mark.parametrize("verify_source", [False, True])
async def test_capped_final_handle_is_identical_in_ready_result_and_cleanup(tmp_path, verify_source):
    h = resolution_harness(
        tmp_path, source_verifier=_production_source_verifier() if verify_source else None,
    )
    ctx = context()
    row = resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    )
    h.control.results[BackendOperation.status].append(Ok(value=row))
    result = await h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert isinstance(result, Ok), result
    handle = result.value
    stream = h.transport._streams[handle.lease_id]
    ready = next(event for event in h.events if event.kind is TransportEventKind.ready)
    assert stream.readiness_observation == row.streams[0]
    assert ready.stream == result.value
    assert handle is stream.handle and ready.stream is handle
    assert handle.video_size == Size(width=1280, height=720)
    assert handle.source_connector == ("DP-1" if verify_source else None)
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        row, streams=(replace(row.streams[0], video_size=Size(width=640, height=360)),),
    )))
    assert isinstance(await h.transport.read_credential_status(h.a, ctx), Ok)
    assert stream.handle is handle
    stop = replace(ctx, operation_id=OperationId(UUID(int=88)), session_generation=2)
    assert isinstance(await h.transport.stop_stream(handle, stop), Ok)
    stopped = next(event for event in h.events if event.kind is TransportEventKind.stopped)
    assert stopped.stream is handle
    assert stopped.context.operation_id == stop.operation_id
    assert h.control.calls(BackendOperation.disconnect)[0]["payload"]["attempt_id"] == str(ctx.operation_id)
    assert handle in h.transport._released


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
    emitted = next(event for event in reversed(h.events) if event.kind is TransportEventKind.credential_request)
    assert emitted.payload.request is prompt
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


@pytest.mark.asyncio
@pytest.mark.parametrize("profile", [
    "doubletake-0.5", "doubletake-0.5+source", "volume", "relay",
])
async def test_auto_profiles_keep_existing_argv_readiness_and_cleanup(tmp_path, profile):
    h = Harness(
        tmp_path, profile="doubletake-0.5" if profile == "doubletake-0.5" else "doubletake-0.5+source",
        owned_daemon_control=True, target_volume=profile in {"volume", "relay"},
        credential_relay=profile == "relay", target_resolution=profile == "relay",
    )
    payloads = []
    original = h.control.request

    async def observe(operation, receiver, payload, ctx, *, dispatch_fence=None):
        payloads.append((operation, payload))
        return await original(operation, receiver, payload, ctx, dispatch_fence=dispatch_fence)

    h.control.request = observe
    handle = await h.handle()
    assert handle.video_size is None
    assert len(h.control.calls(BackendOperation.status)) == (1 if profile == "relay" else 0)
    connect = next(payload for operation, payload in payloads if operation is BackendOperation.connect)
    argv = PublishedDoubletakeProfile(
        socket_path=h.registry.record.socket_path, features=h.features,
    ).try_argv(BackendOperation.connect, h.a, connect)
    options = ("--audio", "on") if profile in {"volume", "relay"} else ()
    assert argv == Ok(value=ProfileCommand(argv=(
        "doubletake-ctl", "-socket", h.registry.record.socket_path,
        "connect", h.a.canonical_host, *options,
    )))
    assert connect.max_resolution is None and connect.attempt_id is None
    assert isinstance(await h.transport.stop_stream(handle, context()), Ok)
    disconnect = next(payload for operation, payload in payloads if operation is BackendOperation.disconnect)
    assert type(disconnect) is EmptyPayload
    assert h.transport._streams == {}
    assert h.scheduler.pending() == ()


@pytest.mark.asyncio
@pytest.mark.parametrize(("refusal", "expected"), [
    ("capability", ErrorCode.unsupported_operation),
    ("virtual", ErrorCode.invalid_input),
    ("virtual_without_capability", ErrorCode.invalid_input),
])
async def test_capped_start_refuses_before_allocation_or_io(tmp_path, refusal, expected):
    h = Harness(tmp_path, target_resolution=refusal == "virtual")
    source = h.source if refusal == "capability" else virtual_handle().source
    result = await h.start(
        source=source, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert_error(result, expected)
    assert h.transport._streams == {}
    assert h.registry.ensure_calls == 0
    assert h.capture.journal.entries == []
    assert h.control.journal.entries == []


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
    h.control.active_attempts[h.a.canonical_host] = "newer-attempt-B"
    h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id=attempt_id, outcome="already_retired",
    )))
    second = await h.transport.stop_stream(handle, stop_context_for(handle))
    assert isinstance(second, Ok)
    assert h.control.active_attempts[h.a.canonical_host] == "newer-attempt-B"
    assert h.a.receiver_id in h.control.connected
    assert handle in h.transport._released and handle.lease_id not in h.transport._streams
    calls = h.control.calls(BackendOperation.disconnect)
    assert [call["payload"]["attempt_id"] for call in calls] == [attempt_id, attempt_id]
    assert all(call["payload"]["resolution_failure_ack"] is True for call in calls)
    assert all(call["context"]["operation_id"] != handle.start_operation_id for call in calls)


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


@pytest.mark.asyncio
@pytest.mark.parametrize("uncertainty", [
    "request-error", "malformed", "wrong-target", "wrong-attempt", "attempt-mismatch", "timeout",
])
async def test_capped_cleanup_uncertainty_retains_exact_retry_obligation(tmp_path, uncertainty):
    h = resolution_harness(tmp_path)
    handle = await start_capped(h, h.a, context())
    other = await start_capped(h, h.b, context(lease=2, operation_id=OperationId(UUID(int=2))))
    stream = h.transport._streams[handle.lease_id]
    attempt_id = str(handle.start_operation_id)
    status_reads = len(h.control.calls(BackendOperation.status))
    if uncertainty == "timeout":
        gate = Gate()
        h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = gate
        pending = asyncio.create_task(h.transport.stop_stream(handle, stop_context_for(handle)))
        await asyncio.wait_for(gate.entered.wait(), timeout=2)
        h.scheduler.advance(5.0)
        result = await pending
        assert_error(result, ErrorCode.cleanup_timeout)
        assert h.transport._streams[handle.lease_id] is stream and not stream.released
        gate.release(Err(error=diagnostic(ErrorCode.transport_failed)))
        await until_cleanup(lambda: not h.transport._tasks)
    else:
        replies = {
            "request-error": Err(error=diagnostic(ErrorCode.transport_failed)),
            "malformed": Ok(value=AckReply(operation="disconnect", target=h.a.canonical_host)),
            "wrong-target": Ok(value=DisconnectReply(
                target=h.b.canonical_host, attempt_id=attempt_id, outcome="active_stopped",
            )),
            "wrong-attempt": Ok(value=DisconnectReply(
                target=h.a.canonical_host, attempt_id="unknown-attempt", outcome="already_retired",
            )),
            "attempt-mismatch": Ok(value=DisconnectReply(
                target=h.a.canonical_host, attempt_id=attempt_id, outcome="attempt_mismatch",
            )),
        }
        h.control.results[BackendOperation.disconnect].append(replies[uncertainty])
        result = await h.transport.stop_stream(handle, stop_context_for(handle))
    assert_error(result, ErrorCode.cleanup_timeout)
    assert h.transport._streams[handle.lease_id] is stream and not stream.released
    assert handle not in h.transport._released
    assert h.control.active_attempts[h.a.canonical_host] == attempt_id
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    assert_error(await h.start(ctx=context(lease=3)), ErrorCode.cleanup_timeout)
    assert len(h.control.calls(BackendOperation.connect)) == 2
    assert h.transport._streams[other.lease_id].handle is other
    assert h.control.active_attempts[h.b.canonical_host] == str(other.start_operation_id)
    h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id=attempt_id, outcome="already_retired",
    )))
    retry = replace(stop_context_for(handle), operation_id=OperationId(UUID(int=100)))
    assert isinstance(await h.transport.stop_stream(handle, retry), Ok)
    assert h.transport._streams[other.lease_id].handle is other
    assert h.control.connected == {h.b.receiver_id}
    assert handle in h.transport._released and stream.released
    assert len(h.control.calls(BackendOperation.status)) == status_reads
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == 2
    assert all(call["payload"]["attempt_id"] == attempt_id for call in calls)
    assert all(call["payload"]["resolution_failure_ack"] is True for call in calls)
    assert [call["context"]["operation_id"] for call in calls] == [
        OperationId(UUID(int=99)), OperationId(UUID(int=100)),
    ]
    stopped = [event for event in h.events if event.kind is TransportEventKind.stopped]
    assert len(stopped) == 1 and stopped[0].stream is handle
    assert isinstance(await h.transport.stop_stream(handle, retry), Ok)
    assert len(h.control.calls(BackendOperation.disconnect)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", ["handle", "retained-attempt"])
async def test_unknown_attempt_cannot_borrow_retirement_evidence(tmp_path, unknown):
    h = resolution_harness(tmp_path)
    handle = await start_capped(h, h.a, context())
    stream = h.transport._streams[handle.lease_id]
    original_attempt_id = str(handle.start_operation_id)
    unknown_operation = OperationId(UUID(int=999))
    unknown_attempt_id = str(unknown_operation)
    candidate = handle
    if unknown == "handle":
        candidate = replace(handle, start_operation_id=unknown_operation)
    else:
        stream.attempt_id = unknown_attempt_id
    h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id=unknown_attempt_id, outcome="already_retired",
    )))
    result = await h.transport.stop_stream(candidate, stop_context_for(handle))
    assert_error(result, ErrorCode.stale_event if unknown == "handle" else ErrorCode.cleanup_timeout)
    assert h.control.calls(BackendOperation.disconnect) == []
    assert h.transport._streams[handle.lease_id] is stream and not stream.released
    assert handle not in h.transport._released and candidate not in h.transport._released
    assert h.control.active_attempts[h.a.canonical_host] == original_attempt_id
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    stream.attempt_id = original_attempt_id
    h.control.results[BackendOperation.disconnect].clear()
    assert isinstance(await h.transport.stop_stream(handle, stop_context_for(handle)), Ok)


@pytest.mark.asyncio
@pytest.mark.parametrize("authority", ["address", "daemon-exit", "daemon-object", "daemon-identity"])
@pytest.mark.parametrize("timing", ["before-dispatch", "during-disconnect"])
async def test_resolution_attempt_does_not_relax_address_or_daemon_cleanup_fences(
    tmp_path, authority, timing,
):
    h = resolution_harness(tmp_path)
    handle = await start_capped(h, h.a, context())
    stream = h.transport._streams[handle.lease_id]
    gate = None
    if timing == "during-disconnect":
        gate = Gate()
        h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = gate
        pending = asyncio.create_task(h.transport.stop_stream(handle, stop_context_for(handle)))
        await asyncio.wait_for(gate.entered.wait(), timeout=2)
    if authority == "address":
        replacement = target("replacement")
        h.transport.update_target(replacement, replacement.receiver_id)
    elif authority == "daemon-exit":
        h.registry.emit("exit", handle.daemon_instance_uuid)
    elif authority == "daemon-object":
        h.transport._daemons[handle.daemon_instance_uuid] = replace(stream.daemon)
    else:
        stream.daemon.record = daemon(10)
    if gate is None:
        result = await h.transport.stop_stream(handle, stop_context_for(handle))
    else:
        gate.release(Ok(value=DisconnectReply(
            target=h.a.canonical_host, attempt_id=str(handle.start_operation_id),
            outcome="active_stopped",
        )))
        result = await pending
    assert_error(result, ErrorCode.cleanup_timeout)
    assert not stream.released and handle not in h.transport._released
    if authority == "daemon-exit":
        assert h.transport._retired[handle] is stream
    else:
        assert h.transport._streams[handle.lease_id] is stream
    assert not any(event.kind is TransportEventKind.stopped for event in h.events)
    calls = h.control.calls(BackendOperation.disconnect)
    assert len(calls) == int(gate is not None)
    assert all(call["payload"]["attempt_id"] == str(handle.start_operation_id) for call in calls)
    assert all(call["payload"]["resolution_failure_ack"] is True for call in calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["active_stopped", "failure_acknowledged", "already_retired"])
async def test_capped_cleanup_concurrent_stops_share_exact_completion(tmp_path, outcome):
    h = resolution_harness(tmp_path)
    handle = await start_capped(h, h.a, context())
    gate = Gate()
    h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = gate
    first = asyncio.create_task(h.transport.stop_stream(handle, stop_context_for(handle)))
    await asyncio.wait_for(gate.entered.wait(), timeout=2)
    second = asyncio.create_task(h.transport.stop_stream(
        handle, replace(stop_context_for(handle), operation_id=OperationId(UUID(int=100))),
    ))
    await _drain_transport()
    assert not first.done() and not second.done()
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    gate.release(Ok(value=DisconnectReply(
        target=h.a.canonical_host, attempt_id=str(handle.start_operation_id), outcome=outcome,
    )))
    results = await asyncio.gather(first, second)
    assert all(isinstance(result, Ok) for result in results)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert handle in h.transport._released and handle.lease_id not in h.transport._streams
    assert h.control.active_attempts.get(h.a.canonical_host) is None
    assert h.a.receiver_id not in h.control.connected
    stopped = [event for event in h.events if event.kind is TransportEventKind.stopped]
    assert len(stopped) == 1 and stopped[0].stream is handle


@pytest.mark.asyncio
@pytest.mark.parametrize(("reply", "confirmed"), [
    (Ok(value=DisconnectReply(
        target="192.0.2.10", attempt_id=str(context().operation_id), outcome="active_stopped",
    )), True),
    (Ok(value=DisconnectReply(
        target="192.0.2.10", attempt_id=str(context().operation_id), outcome="failure_acknowledged",
    )), True),
    (Ok(value=DisconnectReply(
        target="192.0.2.10", attempt_id=str(context().operation_id), outcome="already_retired",
    )), True),
    (Ok(value=DisconnectReply(
        target="192.0.2.11", attempt_id=str(context().operation_id), outcome="active_stopped",
    )), False),
    (Ok(value=DisconnectReply(
        target="192.0.2.10", attempt_id="other", outcome="active_stopped",
    )), False),
    (Ok(value=DisconnectReply(
        target="192.0.2.10", attempt_id=str(context().operation_id), outcome="attempt_mismatch",
    )), False),
    (Ok(value=AckReply(operation="disconnect", target="192.0.2.10")), False),
    (Err(error=diagnostic(ErrorCode.receiver_rejected)), False),
])
async def test_capped_cleanup_requires_exact_completion_receipt(tmp_path, reply, confirmed):
    h = resolution_harness(tmp_path)
    handle = await h.handle(mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)))
    before = len(h.control.calls(BackendOperation.status))
    h.control.active_attempts[h.a.canonical_host] = "new-attempt"
    h.control.results[BackendOperation.disconnect].append(reply)
    result = await h.transport.stop_stream(handle, context(operation_id=OperationId(UUID(int=99))))
    assert isinstance(result, Ok) is confirmed
    if not confirmed:
        assert_error(result, ErrorCode.cleanup_timeout)
    assert (handle.lease_id in h.transport._streams) is not confirmed
    assert len(h.control.calls(BackendOperation.status)) == before
    assert h.control.active_attempts[h.a.canonical_host] == "new-attempt"
    assert h.a.receiver_id in h.control.connected


@pytest.mark.asyncio
async def test_capped_verifier_deadline_does_not_wait_for_cancel_suppression(tmp_path):
    entered = asyncio.Event()
    cancelled = asyncio.Event()
    release = asyncio.Event()

    class WaitingVerifier(SourceVerifier):
        async def verify(self, requested, reported):
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancelled.set()
                await release.wait()
            return await super().verify(requested, reported)

    h = resolution_harness(tmp_path, source_verifier=WaitingVerifier())
    ctx = context()
    h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    )))
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1.0)
        h.scheduler.advance(SOURCE_TIMEOUT)
        await _drain_transport()
        assert cancelled.is_set()
        assert pending.done()
        assert_error(await pending, ErrorCode.unsupported_mode)
        assert h.transport._streams == {}
        assert len(h.control.calls(BackendOperation.disconnect)) == 1
    finally:
        release.set()
        await _drain_transport()
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)


def test_capped_observation_selection_keeps_typed_rows_separate():
    from airplay_linux.transport.doubletake import TargetObservation, select_target_observation

    receiver, other = target(), target("b", address="192.0.2.11")
    attempt = str(context().operation_id)
    report = resolution_status(receiver, "streaming", attempt, video_width=1280, video_height=720)
    exact = report.streams[0]
    missing = replace(exact, attempt_id=None)
    stale = replace(exact, attempt_id=str(UUID(int=999)))
    foreign = replace(exact, target=other.canonical_host)
    failure = ResolutionFailure(target=receiver.canonical_host, attempt_id=attempt, code="resolution_unsupported")
    foreign_failure = replace(failure, target=other.canonical_host)
    report = replace(
        report, streams=(missing, stale, foreign, exact),
        resolution_failures=(failure, foreign_failure),
    )
    selected = select_target_observation(report, receiver.canonical_host, attempt)
    assert type(selected) is TargetObservation
    assert selected.exact_rows == (exact,)
    assert selected.matching_failures == (failure,)
    assert selected.same_target_stale_rows == (stale,)
    assert selected.foreign_rows == (foreign,)
    auto = select_target_observation(report, receiver.canonical_host, None)
    assert auto.exact_rows == (missing, stale, exact)
    assert auto.matching_failures == ()
    assert auto.same_target_stale_rows == ()
    assert auto.foreign_rows == (foreign,)


@pytest.mark.asyncio
@pytest.mark.parametrize("encoded", ["smaller", "oversize", "missing"])
async def test_capped_source_retry_reselects_current_encoded_size(tmp_path, encoded):
    h = resolution_harness(tmp_path, source_verifier=_production_source_verifier())
    ctx = context()
    h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
    )))
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    await _drain_transport()
    assert not pending.done()
    stream = h.transport._streams[ctx.transport_lease_id]
    deadline = stream.verification_deadline
    width = {"smaller": 640, "oversize": 4000, "missing": None}[encoded]
    report = resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=width, video_height=360,
        source=BackendSource(type=1, width=1920, height=1080, x=0, y=0),
    )
    h.control.results[BackendOperation.status].extend(Ok(value=report) for _ in range(60))
    h.scheduler.advance(SOURCE_POLL_INTERVAL)
    await _drain_transport()
    if encoded == "missing":
        assert not pending.done()
        assert stream.verification_deadline == deadline
        h.scheduler.advance(deadline - h.clock.now())
        await _drain_transport()
    result = await pending
    if encoded == "smaller":
        assert isinstance(result, Ok), result
        assert result.value.video_size == Size(width=640, height=360)
        assert result.value.source_connector == "DP-1"
        assert stream.readiness_observation == report.streams[0]
        assert h.control.calls(BackendOperation.disconnect) == []
    else:
        assert_error(result, ErrorCode.unsupported_mode)
        assert not any(event.kind is TransportEventKind.ready for event in h.events)
        assert len(h.control.calls(BackendOperation.disconnect)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("cleanup_confirmed", [True, False])
@pytest.mark.parametrize(("source", "reason"), [
    (
        BackendSource(type=2, width=1920, height=1080, x=0, y=0),
        SourceRefusal.NON_MONITOR_SOURCE,
    ),
    (
        BackendSource(type=1, width=1920, height=1080, x=None, y=None, has_position=False),
        SourceRefusal.MISSING_POSITION,
    ),
    (
        BackendSource(type=1, width=1280, height=720, x=0, y=0),
        SourceRefusal.SIZE_MISMATCH,
    ),
])
async def test_capped_source_refusal_requires_exact_cleanup(tmp_path, source, reason, cleanup_confirmed):
    h = resolution_harness(tmp_path, source_verifier=_production_source_verifier())
    ctx = context()
    h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
        source=source,
    )))
    if not cleanup_confirmed:
        h.control.results[BackendOperation.disconnect].append(
            Err(error=diagnostic(ErrorCode.transport_failed)),
        )
    result = await h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert_error(result, ErrorCode.unsupported_source if cleanup_confirmed else ErrorCode.cleanup_timeout)
    if cleanup_confirmed:
        assert isinstance(result, SourceVerificationRefusal)
        assert result.error.detail == reason.value
        assert result.observation.reason is reason
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    failures = [event for event in h.events if event.kind is TransportEventKind.failed]
    assert len(failures) == 1 and failures[0].payload.diagnostic == result.error
    disconnects = h.control.calls(BackendOperation.disconnect)
    assert len(disconnects) == 1
    assert disconnects[0]["payload"]["attempt_id"] == str(ctx.operation_id)
    assert disconnects[0]["payload"]["resolution_failure_ack"] is True
    assert (ctx.transport_lease_id in h.transport._streams) is not cleanup_confirmed


@pytest.mark.asyncio
@pytest.mark.parametrize("verification_started", [False, True])
@pytest.mark.parametrize("cleanup_confirmed", [True, False])
async def test_capped_protocol_failure_preserves_diagnostic_after_exact_cleanup(
    tmp_path, verification_started, cleanup_confirmed,
):
    h = resolution_harness(tmp_path)
    ctx = context()
    malformed = decode_status('{"ok":true}')
    assert_error(malformed, ErrorCode.dependency_incompatible)
    if verification_started:
        h.control.results[BackendOperation.status].append(Ok(value=resolution_status(
            h.a, "streaming", str(ctx.operation_id),
        )))
    h.control.results[BackendOperation.status].extend(
        malformed for _ in range(STATUS_FAILURE_BUDGET)
    )
    if not cleanup_confirmed:
        h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
            target=h.a.canonical_host, attempt_id=str(UUID(int=999)), outcome="active_stopped",
        )))
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    await _drain_transport()
    for _ in range(STATUS_FAILURE_BUDGET - 1 + int(verification_started)):
        assert not pending.done()
        h.scheduler.advance(SOURCE_POLL_INTERVAL)
        await _drain_transport()
    result = await asyncio.wait_for(pending, timeout=1.0)
    assert_error(
        result, ErrorCode.dependency_incompatible if cleanup_confirmed else ErrorCode.cleanup_timeout,
    )
    if cleanup_confirmed:
        assert result.error == malformed.error
    assert len(h.control.calls(BackendOperation.status)) == STATUS_FAILURE_BUDGET + int(verification_started)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    failures = [event for event in h.events if event.kind is TransportEventKind.failed]
    assert len(failures) == 1 and failures[0].payload.diagnostic == result.error
    disconnects = h.control.calls(BackendOperation.disconnect)
    assert len(disconnects) == 1
    assert disconnects[0]["payload"]["attempt_id"] == str(ctx.operation_id)
    assert disconnects[0]["payload"]["resolution_failure_ack"] is True
    assert (ctx.transport_lease_id in h.transport._streams) is not cleanup_confirmed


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


@pytest.mark.asyncio
@pytest.mark.parametrize("target_volume", [False, True])
async def test_capped_start_retains_policy_and_original_attempt_in_connect(tmp_path, target_volume):
    h = Harness(tmp_path, target_resolution=True, target_volume=target_volume)
    ctx = context()
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    payloads = []
    original = h.control.request

    async def observe(operation, receiver, payload, operation_context, *, dispatch_fence=None):
        if operation is BackendOperation.connect:
            payloads.append(payload)
        return await original(
            operation, receiver, payload, operation_context, dispatch_fence=dispatch_fence,
        )

    h.control.request = observe
    handle = await h.handle(ctx=ctx, mirror_video_policy=policy, initial_volume=VolumeLevel(value=30))
    stream = h.transport._streams[handle.lease_id]
    assert stream.mirror_video_policy == policy
    assert stream.attempt_id == str(ctx.operation_id)
    assert len(payloads) == 1
    payload = payloads[0]
    assert type(payload) is ConnectPayload
    assert payload.max_resolution == Size(width=1920, height=1080)
    assert payload.attempt_id == str(ctx.operation_id)
    assert handle.video_size == Size(width=1280, height=720)
    assert payload.audio == (AudioPolicy(enabled=True) if target_volume else None)
    assert payload.initial_volume == (VolumeLevel(value=30) if target_volume else None)


@pytest.mark.asyncio
async def test_capped_duplicate_matching_rows_refuse_among_unrelated_streams(tmp_path):
    h = resolution_harness(tmp_path)
    ctx = context()
    report = resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
    )
    foreign = replace(report.streams[0], target=h.b.canonical_host, attempt_id="other")
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        report, streams=(foreign, report.streams[0], report.streams[0]),
    )))
    result = await h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    assert_error(result, ErrorCode.unsupported_mode)
    assert len(h.control.calls(BackendOperation.disconnect)) == 1
    assert h.transport._streams == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("observation", ["wide", "tall", "stale"])
async def test_capped_oversize_and_stale_attempt_refuse_without_ready(tmp_path, observation):
    h = resolution_harness(tmp_path)
    ctx = context()
    report = resolution_status(
        h.a, "streaming", str(UUID(int=999)) if observation == "stale" else str(ctx.operation_id),
        video_width=1922 if observation == "wide" else 1280,
        video_height=1082 if observation == "tall" else 720,
    )
    h.control.results[BackendOperation.status].append(Ok(value=report))
    result = await h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    )
    assert_error(result, ErrorCode.unsupported_mode)
    assert not any(event.kind is TransportEventKind.ready for event in h.events)
    call = h.control.calls(BackendOperation.disconnect)[0]
    assert call["payload"]["attempt_id"] == str(ctx.operation_id)
    assert call["payload"]["resolution_failure_ack"] is True
    assert h.transport._streams == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_owner", ["exact", "foreign", "old_attempt"])
async def test_capped_resolution_failure_is_consumed_by_exact_owner(tmp_path, failure_owner):
    h = resolution_harness(tmp_path)
    other = await h.handle(h.b, ctx=context(lease=2))
    h.events.clear()
    ctx = context()
    report = resolution_status(
        h.a, "streaming", str(ctx.operation_id), video_width=1280, video_height=720,
    )
    failure = ResolutionFailure(
        target=h.b.canonical_host if failure_owner == "foreign" else h.a.canonical_host,
        attempt_id=str(UUID(int=999)) if failure_owner == "old_attempt" else str(ctx.operation_id),
        code="resolution_unsupported",
    )
    h.control.results[BackendOperation.status].append(Ok(value=replace(
        report, resolution_failures=(failure,),
    )))
    cleanup = None
    if failure_owner == "exact":
        cleanup = h.control.gates[(BackendOperation.disconnect, h.a.receiver_id)] = Gate()
        h.control.results[BackendOperation.disconnect].append(Ok(value=DisconnectReply(
            target=h.a.canonical_host, attempt_id=str(ctx.operation_id),
            outcome="failure_acknowledged",
        )))
    pending = asyncio.create_task(h.start(
        ctx=ctx, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)),
    ))
    if cleanup is not None:
        await asyncio.wait_for(cleanup.entered.wait(), timeout=1.0)
        stream = h.transport._streams[ctx.transport_lease_id]
        assert stream.resolution_error.error.code is ErrorCode.unsupported_mode
        assert not pending.done()
        assert not any(event.kind is TransportEventKind.failed for event in h.events)
        cleanup.release()
    result = await pending
    if failure_owner == "exact":
        assert_error(result, ErrorCode.unsupported_mode)
        assert len(h.control.calls(BackendOperation.disconnect)) == 1
        assert not any(event.kind is TransportEventKind.ready for event in h.events)
    else:
        assert isinstance(result, Ok), result
        assert h.control.calls(BackendOperation.disconnect) == []
        assert result.value.video_size == Size(width=1280, height=720)
    assert h.transport._streams[other.lease_id].handle == other
    assert h.b.receiver_id in h.control.connected


@pytest.mark.asyncio
@pytest.mark.parametrize("video_size", [None, Size(width=1280, height=720)], ids=["absent", "present"])
async def test_auto_readiness_finalizes_optional_encoded_size_without_polling(tmp_path, video_size):
    h = Harness(tmp_path, target_resolution=True, credential_relay=True)
    row = BackendStream(
        device="Receiver", target=h.a.canonical_host, state="streaming",
        has_audio=False, audio_muted=False, video_size=video_size,
    )
    h.control.results[BackendOperation.status].append(Ok(value=StatusReply(
        state="streaming", device="Receiver", target=h.a.canonical_host,
        has_audio=False, audio_muted=False, needs_credential=False,
        credential_kind=None, streams=(row,),
    )))

    result = await h.start()

    assert isinstance(result, Ok), result
    assert result.value.video_size == video_size
    ready = next(event for event in reversed(h.events) if event.kind is TransportEventKind.ready)
    assert ready.stream == result.value
    assert ready.stream.video_size == video_size
    assert len(h.control.calls(BackendOperation.status)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(("relay", "initial_size", "final_size"), [
    (False, None, Size(width=960, height=540)),
    (True, None, Size(width=960, height=540)),
    (True, Size(width=1280, height=720), Size(width=960, height=540)),
    (True, Size(width=1280, height=720), None),
], ids=["source-only-telemetry", "source-adds-telemetry", "source-replaces-telemetry", "source-clears-telemetry"])
async def test_auto_source_verified_final_row_supplies_encoded_size(
    tmp_path, relay, initial_size, final_size,
):
    verifier = _production_source_verifier()
    h = Harness(
        tmp_path, source_verifier=verifier, physical_source=True,
        source_reporting=True, source_reporting_complete=True,
        target_resolution=True, credential_relay=relay,
    )
    source = BackendSource(type=1, width=1920, height=1080, x=0, y=0)

    def sample(size):
        status = _source_status(h.a, source).value
        return Ok(value=replace(
            status, streams=(replace(status.streams[0], video_size=size),),
        ))

    if relay:
        h.control.results[BackendOperation.status].append(sample(initial_size))
    h.control.results[BackendOperation.status].append(sample(final_size))

    result = await h.start()

    assert isinstance(result, Ok), result
    assert result.value.source_connector == "DP-1"
    ready = next(event for event in h.events if event.kind is TransportEventKind.ready)
    assert ready.stream == result.value
    assert len(h.control.calls(BackendOperation.status)) == (2 if relay else 1)
    assert result.value.video_size == final_size


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["wrong_nested_type", "forged_even_bound", "forged_odd_bound"])
async def test_forged_mirror_policy_refuses_before_allocation(tmp_path, kind):
    h = resolution_harness(tmp_path)
    policy = object.__new__(MirrorVideoPolicy)
    if kind == "wrong_nested_type":
        maximum = object()
    else:
        maximum = object.__new__(Size)
        object.__setattr__(maximum, "width", 16386 if kind == "forged_even_bound" else 1919)
        object.__setattr__(maximum, "height", 1080)
    object.__setattr__(policy, "max_size", maximum)

    try:
        result = await h.start(mirror_video_policy=policy)
    except Exception as error:
        result = error

    assert isinstance(result, Err) and result.error.code is ErrorCode.invalid_input, (
        type(result).__name__, str(result), h.registry.ensure_calls, len(h.transport._streams),
        len(h.control.journal.calls("request")),
    )
    assert h.registry.ensure_calls == 0
    assert not h.transport._streams and not h.control.journal.calls("request")
