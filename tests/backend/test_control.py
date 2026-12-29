"""Control adapter tests for published and application-contract profiles."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from airplay_linux.backend.contract import (
    AckReply,
    BackendFeatures,
    CredentialDispatchFailure,
    DisconnectReply,
    decode_disconnect,
    decode_status,
    features_from_help,
)
from airplay_linux.backend.control import (
    ApplicationContractProfile,
    BackendOperation,
    ConnectPayload,
    CredentialPayload,
    DisconnectPayload,
    EmptyPayload,
    ModesPayload,
    MutePayload,
    PairingPayload,
    OwnershipProof,
    PublishedDoubletakeControl,
    PublishedDoubletakeProfile,
    SourcePayload,
    StatusReply,
    UnsupportedControl,
)
from airplay_linux.diagnostics import diagnostic
from airplay_linux.process.linux import LinuxProcessRunner
from airplay_linux.domain.operations import InstanceId, OperationContext, OperationId, ProcessIdentity
from airplay_linux.domain.ports import CommandOutput
from airplay_linux.domain.resources import AudioPolicy, Err, ErrorCode, Ok, Size, VolumeLevel
from airplay_linux.testing.builders import physical, target
from .target_resolution_fixture import load_target_resolution_help


class _Process:
    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []

    async def run(self, spec, timeout, stdin=None):
        self.calls.append((spec, timeout, stdin))
        outcome = self.outputs.pop(0)
        if callable(outcome):
            return outcome(spec, timeout, stdin)
        return outcome


FIXTURES = Path(__file__).parents[1] / "fixtures" / "backend"

ATTEMPT = "00000000-0000-4000-8000-000000000001"


class _ApplicationContractProcess:
    """Deterministic process fake for the non-live application contract."""

    def __init__(self, operations):
        self.operations = set(operations)
        self.calls = []

    async def run(self, spec, timeout, stdin=None):
        self.calls.append((spec, timeout, stdin))
        operation = spec.argv[3]
        if operation not in self.operations:
            return output(json.dumps({"ok": False, "state": "idle"}), exit_code=1)
        if operation == "status":
            return output(json.dumps(owned_status()))
        if operation in {"mute", "unmute"}:
            target_text = spec.argv[4]
            status = owned_status()
            status["device_ip"] = target_text
            status["audio_muted"] = operation == "mute"
            status["streams"] = [{
                "device": "Living Room",
                "device_ip": target_text,
                "state": "streaming",
                "has_audio": True,
                "audio_muted": operation == "mute",
            }]
            return output(json.dumps(status))
        if operation in {"volume", "audio_off"}:
            return output(json.dumps(volume_status(closed=operation == "audio_off")))
        return output(json.dumps({"ok": True, "state": "streaming"}))


def output(payload, *, exit_code=0, stderr=b""):
    if isinstance(payload, str):
        payload = payload.encode()
    return Ok(value=CommandOutput(exit_code=exit_code, stdout=payload, stderr=stderr))


def _open_fence():
    """A fence that always passes, for tests not about dispatch freshness."""

    return Ok(value=None)


def secure_features():
    return BackendFeatures(
        profile="application-contract-v1",
        version="v1",
        foreground_control=True,
        owner_handshake=True,
        multi_target=True,
        target_bound_pairing=True,
        physical_source=True,
        virtual_source=True,
        audio_probe=True,
        audio_restart=True,
        target_mute=True,
        keyring=True,
        provisional_commit=True,
        cancel_pairing=True,
        revoke_pairing=True,
        query_modes=True,
    )


def secure_profile():
    return PublishedDoubletakeProfile(
        socket_path="/run/user/1000/private.sock",
        name="application-contract-v1",
        version="v1",
        provenance="application-contract-fixture",
        live_support_proven=False,
        features=secure_features(),
        owner_token="owner-token",
        instance_uuid=InstanceId(UUID(int=9)),
        protocol_version="v1",
    )


def owned_status(*, instance=9, owner="owner-token", socket="/run/user/1000/private.sock", pid=123, ticks=456):
    return {
        "ok": True,
        "state": "streaming",
        "device": "Living Room",
        "device_ip": "192.0.2.10",
        "has_audio": True,
        "audio_muted": False,
        "owner_token": owner,
        "instance_uuid": str(UUID(int=instance)),
        "socket_path": socket,
        "protocol_version": "v1",
        "daemon_pid": pid,
        "daemon_start_ticks": ticks,
        "streams": [{
            "device": "Living Room",
            "device_ip": "192.0.2.10",
            "state": "streaming",
            "has_audio": True,
            "audio_muted": False,
        }],
    }


def context():
    return OperationContext(
        operation_id=OperationId(UUID(int=1)),
        session_generation=1,
        endpoint_generation=1,
    )


def volume_profile():
    profile = secure_profile()
    return replace(profile, features=replace(profile.features, target_volume=True))


def resolution_profile():
    sender, ctl, tokens = load_target_resolution_help()
    return PublishedDoubletakeProfile(
        socket_path="/run/private/control.sock",
        features=features_from_help(sender, ctl, advertised=tokens),
    )


def _run_task7_go_trace_test(tmp_path, test_name, test_source):
    from tests.backend.carried_target_resolution_proof import materialize_carried_resolution_proof

    go = Path("/data/home/henry-arch/.local/go/bin/go")
    assert go.is_file()
    repository = Path(__file__).resolve().parents[2]
    proof_root = materialize_carried_resolution_proof(
        tmp_path / f"proof-{test_name.lower()}", source_root=repository,
    )
    test_file = proof_root / "internal" / "daemon" / "task7_trace_test.go"
    test_file.write_text(test_source, encoding="utf-8")

    environment = dict(os.environ)
    for name in (
        "AIRPLAY_LINUX_LIVE_BACKEND", "AIRPLAY_LINUX_LIVE_KDE",
        "AIRPLAY_LINUX_LIVE_HARDWARE",
    ):
        environment.pop(name, None)
    environment.update({
        "CGO_ENABLED": "0", "GOPROXY": "off", "GOSUMDB": "off",
        "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": "",
    })
    environment["PATH"] = f"{go.parent}{os.pathsep}{environment.get('PATH', '')}"
    completed = subprocess.run(
        [str(go), "test", "-count=1", "-v", "-run", f"^{test_name}$", "."],
        cwd=proof_root / "internal" / "daemon",
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    records = tuple(
        json.loads(line.removeprefix("TRACE_JSON="))
        for line in completed.stdout.splitlines()
        if line.startswith("TRACE_JSON=")
    )
    assert records, completed.stdout
    return records


@pytest.fixture
def resolution_control():
    process = _Process([])
    base = secure_profile()
    control = PublishedDoubletakeControl(
        process, replace(base, features=replace(base.features, target_resolution=True)),
    )
    return control, process


def control_volume_payload(operation="volume"):
    from airplay_linux.backend.control import AudioGatePayload, VolumePayload
    return VolumePayload(level=VolumeLevel(value=30)) if operation == "volume" else AudioGatePayload()


def test_volume_profile_uses_exact_targeted_argv():
    from airplay_linux.backend.control import AudioGatePayload, VolumePayload
    profile = PublishedDoubletakeProfile(socket_path="/run/private/control.sock")
    profile = replace(profile, features=replace(profile.features, target_volume=True))
    receiver = target()
    assert profile.argv(BackendOperation.volume, receiver, VolumePayload(level=VolumeLevel(value=30))).argv == (
        "doubletake-ctl", "-socket", "/run/private/control.sock", "volume", "30", receiver.canonical_host,
    )
    assert profile.argv(BackendOperation.audio_off, receiver, AudioGatePayload()).argv == (
        "doubletake-ctl", "-socket", "/run/private/control.sock", "audio", "off", receiver.canonical_host,
    )


@pytest.mark.parametrize("audio,level,suffix", [
    (AudioPolicy(enabled=True), VolumeLevel(value=30), ("--audio", "on", "--volume", "30")),
    (AudioPolicy(enabled=True), None, ("--audio", "on")),
    (AudioPolicy(enabled=False), None, ("--audio", "off")),
    (None, None, ()),
])
def test_volume_capable_connect_argv_and_legacy_refusal(audio, level, suffix):
    profile = volume_profile()
    payload = ConnectPayload(audio=audio, initial_volume=level)
    base = ("doubletake-ctl", "-socket", profile.socket_path, "connect", "192.0.2.10")
    assert profile.argv(BackendOperation.connect, target(), payload).argv == base + suffix
    legacy = replace(profile, features=replace(profile.features, target_volume=False))
    result = legacy.try_argv(BackendOperation.connect, target(), payload)
    if audio is None and level is None:
        assert isinstance(result, Ok) and result.value.argv == base
    else:
        assert isinstance(result, Err) and result.error.code is ErrorCode.unsupported_operation


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
def test_volume_operations_require_feature_target_and_exact_payload(operation):
    profile, payload = volume_profile(), control_volume_payload(operation)
    op = BackendOperation(operation)
    for receiver, argument, expected in (
        (None, payload, ErrorCode.unsupported_operation),
        (target(), EmptyPayload(), ErrorCode.invalid_input),
        (target(), object(), ErrorCode.invalid_input),
        (target(), control_volume_payload("audio_off" if operation == "volume" else "volume"), ErrorCode.invalid_input),
    ):
        result = profile.try_argv(op, receiver, argument)
        assert isinstance(result, Err) and result.error.code is expected
    legacy = replace(profile, features=replace(profile.features, target_volume=False))
    result = legacy.try_argv(op, target(), payload)
    assert isinstance(result, Err) and result.error.code is ErrorCode.unsupported_operation


@pytest.mark.parametrize("value", [True, 0, 30, 30.0, "30", None, object()])
def test_volume_payloads_reject_wrong_domain_types(value):
    from airplay_linux.backend.control import VolumePayload
    with pytest.raises((TypeError, ValueError)):
        VolumePayload(level=value)
    if value is not None:
        with pytest.raises((TypeError, ValueError)):
            ConnectPayload(initial_volume=value)


@pytest.mark.parametrize("value", [True, 0, 1, None, "off", object()])
def test_volume_audio_gate_is_false_only(value):
    from airplay_linux.backend.control import AudioGatePayload
    with pytest.raises((TypeError, ValueError)):
        AudioGatePayload(enabled=value)


@pytest.mark.parametrize("value", [True, False, "on", 1, object()])
def test_volume_connect_policy_is_exact_domain_type(value):
    with pytest.raises((TypeError, ValueError)):
        ConnectPayload(audio=value)


def test_volume_connect_forbids_disabled_level_and_preserves_secret_source_refusals():
    profile = volume_profile()
    for payload, expected in (
        (ConnectPayload(audio=AudioPolicy(enabled=False), initial_volume=VolumeLevel(value=30)), ErrorCode.invalid_input),
        (ConnectPayload(audio=AudioPolicy(), credential="canary-secret"), ErrorCode.unsupported_operation),
        (ConnectPayload(audio=AudioPolicy(), source=physical("canary-secret")), ErrorCode.unsupported_source),
    ):
        result = profile.try_argv(BackendOperation.connect, target(), payload)
        assert isinstance(result, Err) and result.error.code is expected
        assert "canary-secret" not in repr(payload)
        assert "canary-secret" not in repr(result)


def volume_status(*, closed=False, connecting=False):
    status = owned_status()
    status["streams"][0].update(volume=30, volume_state="applied", audio_closed=closed)
    if connecting:
        status.update(state="connecting", has_audio=False, audio_muted=False)
        status.pop("device")
        status.pop("device_ip")
        status["streams"][0].update(state="connecting", has_audio=False)
    return status


@pytest.mark.parametrize("operation,connecting", [("volume", False), ("audio_off", False), ("audio_off", True)])
async def test_volume_live_success_returns_full_status(operation, connecting):
    from airplay_linux.backend.contract import decode_status
    reply = volume_status(closed=operation == "audio_off", connecting=connecting)
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output(json.dumps(reply))])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    notices = []
    control.subscribe(notices.append)
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context(), dispatch_fence=_open_fence)
    assert result == Ok(value=decode_status(reply))
    assert type(result.value) is StatusReply
    assert notices[-1].status == result.value
    assert len(process.calls) == 3


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
@pytest.mark.parametrize("damage", ["aggregate_only", "foreign", "duplicate", "no_latch", "wrong_latch", "missing_entry"])
async def test_volume_live_requires_exact_target_confirmation(operation, damage):
    reply = volume_status(closed=operation == "audio_off")
    if damage in {"aggregate_only", "missing_entry"}:
        reply["streams"] = []
        reply.update(state="idle", has_audio=False, audio_muted=False)
        reply.pop("device")
        reply.pop("device_ip")
    elif damage == "foreign":
        reply["streams"][0]["device_ip"] = reply["device_ip"] = "192.0.2.11"
    elif damage == "duplicate":
        reply["streams"] *= 2
    elif damage == "no_latch":
        del reply["streams"][0]["audio_closed"]
    else:
        reply["streams"][0]["audio_closed"] = operation != "audio_off"
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output(json.dumps(reply))])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context(), dispatch_fence=_open_fence)
    assert isinstance(result, Err) and result.error.code is ErrorCode.audio_volume_failed


@pytest.mark.parametrize("change", [
    {"volume": 40}, {"volume_state": "pending"}, {"volume_state": "refused"},
    {"volume_state": "unrequested"}, {"has_audio": False}, {"volume": None},
])
async def test_volume_live_requires_applied_matching_level_with_audio(change):
    reply = volume_status()
    reply["streams"][0].update(change)
    if "has_audio" in change:
        reply["has_audio"] = change["has_audio"]
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output(json.dumps(reply))])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    result = await control.request(BackendOperation.volume, target(), control_volume_payload(), context(), dispatch_fence=_open_fence)
    assert isinstance(result, Err) and result.error.code is ErrorCode.audio_volume_failed


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
@pytest.mark.parametrize("ok,exit_code,expected", [
    (False, 1, ErrorCode.audio_volume_failed), (False, 0, ErrorCode.daemon_failed),
    (False, 2, ErrorCode.daemon_failed), (True, 1, ErrorCode.daemon_failed),
    ("false", 0, ErrorCode.dependency_incompatible), (None, 0, ErrorCode.dependency_incompatible),
])
async def test_volume_live_rejection_envelope_is_strict_and_sanitized(operation, ok, exit_code, expected):
    reply = volume_status(closed=operation == "audio_off") | {"ok": ok, "error": "canary-secret"}
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output(json.dumps(reply), exit_code=exit_code)])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context(), dispatch_fence=_open_fence)
    assert isinstance(result, Err) and result.error.code is expected
    assert "canary-secret" not in repr(result)


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
@pytest.mark.parametrize("exit_code,expected", [(0, ErrorCode.dependency_incompatible), (1, ErrorCode.daemon_failed)])
async def test_volume_live_malformed_json_preserves_dependency_errors(operation, exit_code, expected):
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output("canary-secret", exit_code=exit_code)])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context(), dispatch_fence=_open_fence)
    assert isinstance(result, Err) and result.error.code is expected
    assert "canary-secret" not in repr(result)


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
@pytest.mark.parametrize("change,expected", [
    ({"owner_token": "foreign"}, ErrorCode.ownership_mismatch),
    ({"instance_uuid": str(UUID(int=99))}, ErrorCode.ownership_mismatch),
    ({"socket_path": "/foreign.sock"}, ErrorCode.stale_socket),
    ({"protocol_version": "foreign"}, ErrorCode.dependency_incompatible),
])
async def test_volume_live_checks_ownership_metadata(operation, change, expected):
    reply = volume_status(closed=operation == "audio_off") | change
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output(json.dumps(reply))])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context(), dispatch_fence=_open_fence)
    assert isinstance(result, Err) and result.error.code is expected


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
async def test_volume_live_missing_fence_never_does_any_io(operation):
    process = _Process([])
    control = PublishedDoubletakeControl(process, volume_profile())
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context())
    assert isinstance(result, Err) and result.error.code is ErrorCode.dependency_incompatible
    assert process.calls == []


@pytest.mark.parametrize("level", [0, 100])
async def test_volume_live_receipt_uses_original_target_in_multistream_status(level):
    from airplay_linux.backend.control import VolumePayload
    reply = volume_status()
    reply["streams"][0]["volume"] = 70
    reply["streams"].append({
        "device": "Office", "device_ip": "192.0.2.11", "state": "streaming",
        "has_audio": True, "audio_muted": level == 0,
        "volume": level, "volume_state": "applied", "audio_closed": False,
    })
    process = _Process([output(json.dumps(owned_status())), output(json.dumps(owned_status())), output(json.dumps(reply))])
    control = PublishedDoubletakeControl(process, volume_profile())
    assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
    result = await control.request(
        BackendOperation.volume, target("b", address="192.0.2.11"), VolumePayload(level=VolumeLevel(value=level)),
        context(), dispatch_fence=_open_fence,
    )
    assert isinstance(result, Ok) and isinstance(result.value, StatusReply)
    assert result.value.streams[1].volume == level
    assert process.calls[-1][0].argv[-3:] == ("volume", str(level), "192.0.2.11")


@pytest.mark.parametrize("operation", ["volume", "audio_off"])
@pytest.mark.parametrize("stage", ["missing_fence", "stale_target", "rejected_owner", "late_owner", "valid"])
async def test_volume_live_public_authority_keeps_fence_and_confirmation(operation, stage):
    proof = OwnershipProof(kind="evidence", daemon=ProcessIdentity(pid=300, start_ticks=3), socket_entry=(1, 2), generation=1, handshake=None)
    calls, current = [], True
    class Authority:
        def allows(self, operation):
            return True
        async def authorize(self, record, operation, target, fence):
            nonlocal current
            calls.append("authorize")
            if stage == "rejected_owner":
                return Err(error=diagnostic(ErrorCode.ownership_mismatch))
            if stage == "stale_target":
                current = False
            return Ok(value=proof)
        async def prove(self, record):
            calls.append("prove")
            return Ok(value=proof)
        async def confirm(self, record, original):
            calls.append("confirm")
            assert original == proof
            return Err(error=diagnostic(ErrorCode.ownership_mismatch)) if stage == "late_owner" else Ok(value=None)
    reply = volume_status(closed=operation == "audio_off")
    for key in ("owner_token", "instance_uuid", "socket_path", "protocol_version", "daemon_pid", "daemon_start_ticks"):
        del reply[key]
    process = _Process([output(json.dumps(reply))])
    profile = volume_profile()
    profile = replace(profile, owner_token=None, instance_uuid=None, protocol_version=None, features=replace(profile.features, profile="doubletake-0.5+source", owned_daemon_control=True, owner_handshake=False))
    control = PublishedDoubletakeControl(process, profile, record=object(), authority=Authority())
    def fence():
        calls.append("fence")
        return Ok(value=None) if current else Err(error=diagnostic(ErrorCode.stale_target))
    result = await control.request(BackendOperation(operation), target(), control_volume_payload(operation), context(), dispatch_fence=None if stage == "missing_fence" else fence)
    if stage == "valid":
        assert isinstance(result, Ok) and isinstance(result.value, StatusReply)
    else:
        expected = {
            "missing_fence": ErrorCode.dependency_incompatible, "stale_target": ErrorCode.stale_target,
            "rejected_owner": ErrorCode.ownership_mismatch, "late_owner": ErrorCode.ownership_mismatch,
        }[stage]
        assert isinstance(result, Err) and result.error.code is expected
    assert len(process.calls) == (1 if stage in {"valid", "late_owner"} else 0)
    if stage == "missing_fence":
        assert calls == []
    elif stage in {"valid", "late_owner"}:
        assert calls == ["authorize", "prove", "fence", "confirm"]


def test_application_contract_profile_is_explicitly_non_live_and_secret_free():
    profile = ApplicationContractProfile(socket_path="/run/user/1000/private.sock")
    argv = profile.argv(
        BackendOperation.submit_pairing,
        target(),
        PairingPayload(credential="contract-secret"),
    )

    assert profile.provenance == "application-contract-fixture"
    assert profile.live_support_proven is False
    assert profile.protocol_version == "v1"
    assert "contract-secret" not in repr(profile)
    assert "contract-secret" not in repr(argv)
    with pytest.raises(ValueError):
        ApplicationContractProfile(
            socket_path="/run/user/1000/private.sock",
            live_support_proven=True,
        )


def test_application_contract_fake_exercises_every_typed_operation():
    contract = json.loads((FIXTURES / "contract-v1.json").read_text())
    operations = {item["operation"] for item in contract["requests"]}
    process = _ApplicationContractProcess(operations)
    control = PublishedDoubletakeControl(
        process,
        ApplicationContractProfile(
            socket_path="/run/user/1000/private.sock",
            owner_token="owner-token",
            instance_uuid=InstanceId(UUID(int=9)),
        ),
    )
    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    notices = []
    subscription = control.subscribe(notices.append)

    payloads = {
        BackendOperation.status: EmptyPayload(),
        BackendOperation.discover: EmptyPayload(),
        BackendOperation.devices: EmptyPayload(),
        BackendOperation.connect: ConnectPayload(),
        BackendOperation.disconnect: EmptyPayload(),
        BackendOperation.mute: MutePayload(muted=True),
        BackendOperation.unmute: MutePayload(muted=False),
        BackendOperation.volume: control_volume_payload(),
        BackendOperation.audio_off: control_volume_payload("audio_off"),
        BackendOperation.query_modes: ModesPayload(),
        BackendOperation.start_audio: SourcePayload(source=physical()),
        BackendOperation.restart_audio: SourcePayload(source=physical()),
        BackendOperation.begin_pairing: PairingPayload(credential="secret"),
        BackendOperation.submit_pairing: PairingPayload(credential="secret"),
        BackendOperation.cancel_pairing: EmptyPayload(),
        BackendOperation.prepare_pairing: PairingPayload(credential="secret"),
        BackendOperation.commit_pairing: PairingPayload(credential="secret"),
        BackendOperation.revoke_pairing: EmptyPayload(),
        BackendOperation.mark_invalid: EmptyPayload(),
        BackendOperation.shutdown: EmptyPayload(),
    }
    assert set(payloads) == set(BackendOperation)
    assert {op.value for op in payloads} == operations
    for operation, payload in payloads.items():
        selected_control = control
        if operation in {BackendOperation.volume, BackendOperation.audio_off}:
            assert control._profile.features.target_volume is False
            capable = replace(control._profile, features=replace(control._profile.features, target_volume=True))
            selected_control = PublishedDoubletakeControl(process, capable)
            assert isinstance(asyncio.run(selected_control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
        operation_target = None if operation in {
            BackendOperation.status,
            BackendOperation.discover,
            BackendOperation.devices,
            BackendOperation.shutdown,
        } else target()
        result = asyncio.run(selected_control.request(
            operation, operation_target, payload, context(), dispatch_fence=_open_fence,
        ))
        assert isinstance(result, Ok), operation
        if operation in {BackendOperation.volume, BackendOperation.audio_off}:
            assert isinstance(result.value, StatusReply)
        elif operation not in {
            BackendOperation.status,
            BackendOperation.discover,
            BackendOperation.devices,
        }:
            assert result.value.operation == operation.value

    assert all("secret" not in repr(call[0].argv) for call in process.calls)
    assert all(call[2] is None for call in process.calls)
    assert any(notice.kind.value == "status" for notice in notices)
    assert any(notice.kind.value == "stream" for notice in notices)
    subscription.close()


@pytest.mark.parametrize(
    ("operation", "feature"),
    [
        (BackendOperation.connect, "owner_handshake"),
        (BackendOperation.disconnect, "multi_target"),
        (BackendOperation.mute, "target_mute"),
        (BackendOperation.unmute, "target_mute"),
        (BackendOperation.volume, "multi_target"),
        (BackendOperation.audio_off, "multi_target"),
        (BackendOperation.volume, "owner_handshake"),
        (BackendOperation.audio_off, "owner_handshake"),
        (BackendOperation.volume, "target_volume"),
        (BackendOperation.audio_off, "target_volume"),
        (BackendOperation.query_modes, "query_modes"),
        (BackendOperation.start_audio, "audio_restart"),
        (BackendOperation.restart_audio, "audio_restart"),
        (BackendOperation.begin_pairing, "target_bound_pairing"),
        (BackendOperation.submit_pairing, "keyring"),
        (BackendOperation.cancel_pairing, "cancel_pairing"),
        (BackendOperation.prepare_pairing, "provisional_commit"),
        (BackendOperation.commit_pairing, "provisional_commit"),
        (BackendOperation.revoke_pairing, "revoke_pairing"),
        (BackendOperation.mark_invalid, "revoke_pairing"),
        (BackendOperation.shutdown, "owner_handshake"),
    ],
)
def test_application_contract_capability_denial_is_fail_closed(operation, feature):
    profile = ApplicationContractProfile(
        socket_path="/run/user/1000/private.sock",
        features=replace(secure_features(), **{
            "target_volume": operation in {BackendOperation.volume, BackendOperation.audio_off},
            feature: False,
        }),
    )
    process = _Process([])
    control = PublishedDoubletakeControl(process, profile)
    payload = MutePayload(muted=True) if operation in {BackendOperation.mute, BackendOperation.unmute} else EmptyPayload()
    if operation in {BackendOperation.volume, BackendOperation.audio_off}:
        payload = control_volume_payload(operation.value)
    if operation in {BackendOperation.query_modes}:
        payload = ModesPayload()
    if operation in {BackendOperation.start_audio, BackendOperation.restart_audio}:
        payload = SourcePayload(source=physical())
    if operation in {BackendOperation.begin_pairing, BackendOperation.submit_pairing, BackendOperation.prepare_pairing, BackendOperation.commit_pairing}:
        payload = PairingPayload(credential="secret")

    result = asyncio.run(control.request(
        operation,
        None if operation is BackendOperation.shutdown else target(),
        payload,
        context(),
    ))

    assert isinstance(result, Err)
    assert result.error.code is (
        ErrorCode.unsupported_operation if feature == "target_volume" else ErrorCode.dependency_incompatible
    )
    assert process.calls == []


def test_profile_maps_only_explicit_target_scoped_published_commands():
    profile = PublishedDoubletakeProfile(socket_path="/run/user/1000/airplay-linux/doubletake.sock")
    receiver = target()

    assert profile.argv(BackendOperation.status, None, EmptyPayload()).argv == (
        "doubletake-ctl", "-socket", profile.socket_path, "status"
    )
    assert profile.argv(BackendOperation.disconnect, receiver, EmptyPayload()).argv[-2:] == (
        "disconnect", receiver.canonical_host
    )
    assert profile.argv(BackendOperation.mute, receiver, EmptyPayload()).argv[-2:] == (
        "mute", receiver.canonical_host
    )
    assert profile.argv(BackendOperation.unmute, receiver, EmptyPayload()).argv[-2:] == (
        "unmute", receiver.canonical_host
    )


@pytest.mark.parametrize("capable", [False, True])
def test_profile_refuses_unqualified_destructive_controls(capable):
    profile = PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock")
    profile = replace(profile, features=replace(profile.features, target_volume=capable))
    operations = (BackendOperation.disconnect, BackendOperation.mute, BackendOperation.unmute)
    if capable:
        operations += (BackendOperation.volume, BackendOperation.audio_off)
    for operation in operations:
        payload = control_volume_payload(operation.value) if operation in {BackendOperation.volume, BackendOperation.audio_off} else EmptyPayload()
        result = profile.try_argv(operation, None, payload)
        assert isinstance(result, Err)
        assert result.error.code is ErrorCode.unsupported_operation


def test_profile_never_places_secret_payload_in_argv():
    profile = PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock")
    payload = ConnectPayload(credential="canary-secret")

    result = profile.try_argv(BackendOperation.connect, target(), payload)

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.unsupported_operation
    assert "canary-secret" not in repr(payload)


def test_unknown_or_negated_contract_cannot_open_connect_io():
    from airplay_linux.backend.contract import features_from_help

    features = features_from_help(
        "doubletake 99.1.0\\nUnsupported: foreground owner-token instance-uuid handshake "
        "physical source connector verify keyring transaction provisional commit pairing "
        "cancel-pairing revoke-pairing query-modes",
        "status\\ndiscover\\ndevices\\nconnect [target] [PIN-or-password]\\n"
        "disconnect [target]\\nmute [target]\\nunmute [target]\\n"
        "Unsupported: target-bound pairing",
    )
    process = _Process([])
    control = PublishedDoubletakeControl(
        process,
        PublishedDoubletakeProfile(
            socket_path="/run/user/1000/private.sock",
            features=features,
        ),
    )

    result = asyncio.run(control.request(
        BackendOperation.connect, target(), EmptyPayload(), context(),
    ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible
    assert process.calls == []


def test_control_decodes_omitted_empty_discovery_response():
    process = _Process([output(json.dumps({"ok": True, "state": "idle"}))])
    control = PublishedDoubletakeControl(
        process,
        PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"),
    )

    result = asyncio.run(control.request(BackendOperation.discover, None, EmptyPayload(), None))

    assert isinstance(result, Ok)
    assert result.value.devices == ()


def test_control_decodes_status_reply_without_exposing_backend_error_text():
    process = _Process([
        output(json.dumps({
            "ok": True,
            "state": "streaming",
            "device": "Living Room",
            "device_ip": "192.0.2.10",
            "has_audio": True,
            "audio_muted": False,
            "streams": [{
                "device": "Living Room",
                "device_ip": "192.0.2.10",
                "state": "streaming",
                "has_audio": True,
                "audio_muted": False,
            }],
        }))
    ])
    control = PublishedDoubletakeControl(
        process,
        PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"),
    )

    result = asyncio.run(control.request(BackendOperation.status, None, EmptyPayload(), None))

    assert isinstance(result, Ok)
    assert isinstance(result.value, StatusReply)
    assert result.value.state == "streaming"
    assert result.value.streams[0].target == "192.0.2.10"


@pytest.mark.parametrize("operation", [BackendOperation.disconnect, BackendOperation.volume, BackendOperation.audio_off])
def test_mutation_requires_authenticated_owner_before_any_mutation_io(operation):
    process = _Process([])
    profile = secure_profile() if operation is BackendOperation.disconnect else volume_profile()
    payload = EmptyPayload() if operation is BackendOperation.disconnect else control_volume_payload(operation.value)
    control = PublishedDoubletakeControl(process, profile)

    result = asyncio.run(control.request(operation, target(), payload, context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible
    assert process.calls == []


def test_mutation_rejects_a_stale_daemon_instance_before_sending_command():
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status(instance=10))),
    ])
    control = PublishedDoubletakeControl(process, secure_profile())

    handshake = asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9))))
    assert isinstance(handshake, Ok)
    result = asyncio.run(control.request(BackendOperation.disconnect, target(), EmptyPayload(), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.ownership_mismatch
    assert len(process.calls) == 2
    assert all(call[0].argv[3] != "disconnect" for call in process.calls)


def test_control_rejects_malformed_json():
    process = _Process([output(b"not-json")])
    control = PublishedDoubletakeControl(
        process,
        PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"),
    )

    result = asyncio.run(control.request(BackendOperation.status, None, EmptyPayload(), None))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible
    assert "not-json" not in result.error.message


def test_control_rejects_wrong_owner_and_mismatched_socket_metadata():
    for metadata in (
        {"owner_token": "wrong", "instance_uuid": str(UUID(int=9))},
        {"owner_token": "owner", "instance_uuid": str(UUID(int=9)), "socket_path": "/other.sock"},
    ):
        process = _Process([output(json.dumps({
            "ok": True,
            "state": "idle",
            "has_audio": False,
            "audio_muted": False,
            **metadata,
        }))])
        control = PublishedDoubletakeControl(
            process,
            PublishedDoubletakeProfile(
                socket_path="/run/user/1000/private.sock",
                owner_token="owner",
                instance_uuid=InstanceId(UUID(int=9)),
            ),
        )

        result = asyncio.run(control.request(BackendOperation.status, None, EmptyPayload(), None))

        assert isinstance(result, Err)
        assert result.error.code in {ErrorCode.ownership_mismatch, ErrorCode.stale_socket}


def test_unsupported_control_rejects_without_process_io():
    process = _Process([])
    control = UnsupportedControl()

    result = asyncio.run(control.request(
        BackendOperation.connect, target(), EmptyPayload(), context(),
    ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.unsupported_operation
    assert process.calls == []


def test_published_control_fails_closed_per_operation_before_process_io():
    process = _Process([])
    control = PublishedDoubletakeControl(
        process,
        PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"),
    )

    result = asyncio.run(control.request(BackendOperation.connect, target(), EmptyPayload(), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible
    assert process.calls == []


class _SlowProcess:
    async def run(self, spec, timeout, stdin=None):
        await asyncio.sleep(1)


@pytest.mark.parametrize("disabled", [
    None, "target_bound_pairing", "provisional_commit", "cancel_pairing", "revoke_pairing",
])
def test_connect_does_not_consult_each_former_pairing_prerequisite(disabled):
    from airplay_linux.process.ownership import EvidenceAuthority
    from airplay_linux.process.procfs import TerminationEvidence

    pairing = {name: disabled is not None and name != disabled for name in (
        "target_bound_pairing", "provisional_commit", "cancel_pairing", "revoke_pairing",
    )}
    features = replace(
        secure_features(), profile="doubletake-0.5+source", version="0.5.0",
        foreground_control=False, owner_handshake=False, owned_daemon_control=True,
        physical_source=True, virtual_source=False, **pairing,
    )
    authority = EvidenceAuthority(
        receipts=lambda: (), process=object(), evidence_factory=TerminationEvidence, features=features,
    )
    control = PublishedDoubletakeControl(
        _Process([]), PublishedDoubletakeProfile(socket_path="/run/private.sock", features=features),
        record=object(), authority=authority,
    )
    assert control._available(BackendOperation.connect) is True


async def test_pairing_operation_flag_truth_table_rejects_only_missing_own_flags():
    requirements = {
        BackendOperation.begin_pairing: ("target_bound_pairing", "cancel_pairing"),
        BackendOperation.submit_pairing: ("target_bound_pairing", "keyring", "provisional_commit"),
        BackendOperation.prepare_pairing: ("target_bound_pairing", "keyring", "provisional_commit"),
        BackendOperation.commit_pairing: ("keyring", "provisional_commit"),
        BackendOperation.mark_invalid: ("revoke_pairing",),
        BackendOperation.revoke_pairing: ("revoke_pairing",),
        BackendOperation.cancel_pairing: ("cancel_pairing",),
    }
    pairing_flags = {"target_bound_pairing", "keyring", "provisional_commit", "cancel_pairing", "revoke_pairing"}
    for operation, own_flags in requirements.items():
        flags = {name: name in own_flags for name in pairing_flags}
        profile = ApplicationContractProfile(
            socket_path="/run/user/1000/private.sock", owner_token="owner-token",
            instance_uuid=InstanceId(UUID(int=9)), features=replace(secure_features(), **flags),
        )
        process = _ApplicationContractProcess({"status", operation.value})
        control = PublishedDoubletakeControl(process, profile)
        assert control._available(operation) is True, operation
        assert isinstance(await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok)
        admitted = await control.request(operation, target(), EmptyPayload(), context())
        assert isinstance(admitted, Ok), (operation, admitted)
        assert [call[0].argv[3] for call in process.calls] == ["status", "status", operation.value]
        for flag in own_flags:
            blocked = replace(profile.features, **{flag: False})
            blocked_process = _Process([])
            blocked_control = PublishedDoubletakeControl(blocked_process, replace(profile, features=blocked))
            assert blocked_control._available(operation) is False, (operation, flag)
            refused = await blocked_control.request(operation, target(), EmptyPayload(), context())
            assert isinstance(refused, Err) and refused.error.code is ErrorCode.dependency_incompatible
            assert blocked_process.calls == []


@pytest.mark.parametrize("operation", [op for op in BackendOperation if op not in {
    BackendOperation.status, BackendOperation.discover, BackendOperation.devices,
}])
def test_fixture_mutations_still_require_owner_handshake(operation):
    profile = replace(secure_profile(), features=replace(
        secure_features(), owner_handshake=False,
        target_volume=operation in {BackendOperation.volume, BackendOperation.audio_off},
    ))
    control = PublishedDoubletakeControl(_Process([]), profile)
    assert control._available(operation) is False


@pytest.mark.parametrize("operation", [BackendOperation.connect, BackendOperation.volume, BackendOperation.audio_off])
def test_replacement_between_authorization_and_dispatch_refuses(operation):
    daemon = ProcessIdentity(pid=300, start_ticks=3)
    first = OwnershipProof(
        kind="evidence", daemon=daemon, socket_entry=(1, 2), generation=1,
        handshake=None,
    )
    replacement = replace(first, generation=2)

    class Authority:
        async def authorize(self, record, operation, target, fence):
            return Ok(value=first)

        async def prove(self, record):
            return Ok(value=replacement)

        def allows(self, requested):
            return requested is operation

        async def confirm(self, record, proof):
            return Ok(value=None)

    process = _Process([])
    control = PublishedDoubletakeControl(
        process,
        PublishedDoubletakeProfile(
            socket_path="/run/private.sock",
            features=replace(
                secure_features(), profile="doubletake-0.5", version="0.5.0",
                foreground_control=False, owner_handshake=False,
                owned_daemon_control=True, physical_source=True,
                target_volume=operation in {BackendOperation.volume, BackendOperation.audio_off},
            ),
        ),
        record=object(), authority=Authority(),
    )

    result = asyncio.run(control.request(
        operation, target(), ConnectPayload() if operation is BackendOperation.connect else control_volume_payload(operation.value), context(),
        dispatch_fence=_open_fence, ownership_proof=first,
    ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.stale_event
    assert process.calls == []


class _GatedProcess:
    """Process fake that can suspend one selected command before it completes."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.gate_operation = None
        self.gated = False
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def run(self, spec, timeout, stdin=None):
        self.calls.append((spec, timeout, stdin))
        if (
            self.gate_operation is not None
            and spec.argv[3] == self.gate_operation
            and not self.gated
        ):
            self.gated = True
            self.entered.set()
            await self.release.wait()
        return self.outputs.pop(0)


@pytest.mark.parametrize("operation", [BackendOperation.disconnect, BackendOperation.volume, BackendOperation.audio_off])
def test_dispatch_fence_runs_after_ownership_revalidation_and_blocks_spawn(operation):
    async def scenario():
        process = _GatedProcess([
            output(json.dumps(owned_status())),
            output(json.dumps(owned_status())),
            output(json.dumps({"ok": True, "state": "idle"})),
        ])
        profile = secure_profile() if operation is BackendOperation.disconnect else volume_profile()
        payload = EmptyPayload() if operation is BackendOperation.disconnect else control_volume_payload(operation.value)
        control = PublishedDoubletakeControl(process, profile)
        assert isinstance(
            await control.handshake("owner-token", InstanceId(UUID(int=9))), Ok,
        )
        process.gate_operation = "status"
        seen = []

        def fence():
            seen.append(len(process.calls))
            return Err(error=diagnostic(ErrorCode.stale_target))

        pending = asyncio.create_task(control.request(
            operation, target(), payload, context(),
            dispatch_fence=fence,
        ))
        await asyncio.wait_for(process.entered.wait(), timeout=1)
        assert seen == []
        process.release.set()
        result = await pending
        assert isinstance(result, Err)
        assert result.error.code is ErrorCode.stale_target
        assert seen == [2]
        assert [call[0].argv[3] for call in process.calls] == ["status", "status"]

    asyncio.run(scenario())


@pytest.mark.parametrize("operation", [BackendOperation.disconnect, BackendOperation.volume, BackendOperation.audio_off])
def test_dispatch_fence_passing_allows_exactly_one_mutating_command(operation):
    reply = {"ok": True, "state": "idle"} if operation is BackendOperation.disconnect else volume_status(closed=operation is BackendOperation.audio_off)
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps(reply)),
    ])
    profile = secure_profile() if operation is BackendOperation.disconnect else volume_profile()
    payload = EmptyPayload() if operation is BackendOperation.disconnect else control_volume_payload(operation.value)
    control = PublishedDoubletakeControl(process, profile)
    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    seen = []

    def fence():
        seen.append(len(process.calls))
        return Ok(value=None)

    result = asyncio.run(control.request(
        operation, target(), payload, context(),
        dispatch_fence=fence,
    ))

    assert isinstance(result, Ok)
    assert seen == [2]
    wire_operation = "audio" if operation is BackendOperation.audio_off else operation.value
    assert [call[0].argv[3] for call in process.calls] == ["status", "status", wire_operation]


@pytest.mark.parametrize("operation", [BackendOperation.disconnect, BackendOperation.volume, BackendOperation.audio_off])
def test_failed_ownership_revalidation_never_consults_the_dispatch_fence(operation):
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status(instance=10))),
    ])
    profile = secure_profile() if operation is BackendOperation.disconnect else volume_profile()
    payload = EmptyPayload() if operation is BackendOperation.disconnect else control_volume_payload(operation.value)
    control = PublishedDoubletakeControl(process, profile)
    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)

    def fence():
        raise AssertionError("fence must not run when ownership revalidation failed")

    result = asyncio.run(control.request(
        operation, target(), payload, context(),
        dispatch_fence=fence,
    ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.ownership_mismatch
    assert [call[0].argv[3] for call in process.calls] == ["status", "status"]


def test_dispatch_fence_does_not_gate_read_only_commands():
    process = _Process([output(json.dumps({
        "ok": True, "state": "idle", "has_audio": False, "audio_muted": False,
    }))])
    control = PublishedDoubletakeControl(
        process, PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"),
    )

    def fence():
        raise AssertionError("read-only commands have no dispatch fence")

    result = asyncio.run(control.request(
        BackendOperation.status, None, EmptyPayload(), None, dispatch_fence=fence,
    ))

    assert isinstance(result, Ok)
    assert [call[0].argv[3] for call in process.calls] == ["status"]


def test_mute_confirmation_comes_from_the_exact_target_stream():
    receiver_b = target(address="192.0.2.11")
    status = owned_status()
    status["streams"] = [
        {
            "device": "Living Room",
            "device_ip": "192.0.2.10",
            "state": "streaming",
            "has_audio": True,
            "audio_muted": False,
        },
        {
            "device": "Office",
            "device_ip": "192.0.2.11",
            "state": "streaming",
            "has_audio": True,
            "audio_muted": True,
        },
    ]
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(status)),
        output(json.dumps(status)),
    ])
    control = PublishedDoubletakeControl(process, secure_profile())

    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    result = asyncio.run(control.request(BackendOperation.mute, receiver_b, MutePayload(muted=True), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Ok)
    assert result.value.target == "192.0.2.11"
    assert result.value.muted is True


def test_unmute_confirmation_comes_from_the_exact_target_stream():
    receiver_b = target(address="192.0.2.11")
    status = owned_status()
    status["device"] = "Office"
    status["device_ip"] = "192.0.2.11"
    status["streams"] = [{
        "device": "Office",
        "device_ip": "192.0.2.11",
        "state": "streaming",
        "has_audio": True,
        "audio_muted": False,
    }]
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps(status)),
    ])
    control = PublishedDoubletakeControl(process, secure_profile())

    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    result = asyncio.run(control.request(BackendOperation.unmute, receiver_b, MutePayload(muted=False), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Ok)
    assert result.value.target == "192.0.2.11"
    assert result.value.muted is False


def test_mute_confirmation_rejects_missing_or_ambiguous_target_stream():
    receiver_b = target(address="192.0.2.11")
    status = owned_status()
    status["streams"] = [{
        "device": "Living Room",
        "device_ip": "192.0.2.10",
        "state": "streaming",
        "has_audio": True,
        "audio_muted": False,
    }]
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps(status)),
    ])
    control = PublishedDoubletakeControl(process, secure_profile())

    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    result = asyncio.run(control.request(BackendOperation.mute, receiver_b, EmptyPayload(), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.audio_mute_failed


def test_valid_cli_mute_rejection_uses_fixed_audio_diagnostic():
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps({
            "ok": False,
            "state": "streaming",
            "error": "no active stream to 192.0.2.11",
        }), exit_code=1),
    ])
    control = PublishedDoubletakeControl(process, secure_profile())

    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    result = asyncio.run(control.request(BackendOperation.mute, target(address="192.0.2.11"), MutePayload(muted=True), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.audio_mute_failed
    assert "no active" not in result.error.message


def test_valid_cli_rejection_exit_is_not_reported_as_daemon_failure():
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps({
            "ok": False,
            "state": "streaming",
            "error": "no active stream to 192.0.2.11",
        }), exit_code=1),
    ])
    control = PublishedDoubletakeControl(process, secure_profile())

    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    result = asyncio.run(control.request(BackendOperation.disconnect, target(address="192.0.2.11"), EmptyPayload(), context(),
            dispatch_fence=_open_fence,
        ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.receiver_rejected
    assert "192.0.2.11" not in result.error.message
    assert "no active" not in result.error.message


def test_malformed_nonzero_output_is_still_a_daemon_failure():
    process = _Process([output("not-json", exit_code=1)])
    control = PublishedDoubletakeControl(process, PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"))

    result = asyncio.run(control.request(BackendOperation.status, None, EmptyPayload(), None))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.daemon_failed


def test_control_timeout_is_bounded_and_sanitized():
    control = PublishedDoubletakeControl(
        _SlowProcess(),
        PublishedDoubletakeProfile(socket_path="/run/user/1000/private.sock"),
        timeout=0.001,
    )

    result = asyncio.run(control.request(BackendOperation.status, None, EmptyPayload(), None))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.daemon_failed


def test_subscriptions_are_idempotently_closed_and_notified():
    process = _Process([])
    control = UnsupportedControl()
    seen = []
    subscription = control.subscribe(seen.append)
    subscription.close()
    subscription.close()
    asyncio.run(control.close())
    assert seen == []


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


def test_resolution_disconnect_reply_is_typed_and_attempt_correlated():
    attempt = "00000000-0000-4000-8000-000000000001"
    features = replace(secure_features(), target_resolution=True)
    profile = PublishedDoubletakeProfile(
        socket_path="/run/user/1000/private.sock",
        features=features,
        owner_token="owner-token",
        instance_uuid=InstanceId(UUID(int=9)),
        protocol_version="v1",
    )
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps({
            "ok": True, "target": "192.0.2.10", "attempt_id": attempt,
            "disconnect_outcome": "active_stopped",
        })),
    ])
    control = PublishedDoubletakeControl(process, profile)
    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    result = asyncio.run(control.request(
        BackendOperation.disconnect, target(),
        DisconnectPayload(attempt_id=attempt), context(), dispatch_fence=_open_fence,
    ))
    assert isinstance(result, Ok)
    assert isinstance(result.value, DisconnectReply)
    assert result.value.target == "192.0.2.10"
    assert result.value.attempt_id == attempt
    assert result.value.outcome == "active_stopped"


@pytest.mark.parametrize("outcome", [
    "active_stopped", "failure_acknowledged", "already_retired", "attempt_mismatch",
])
@pytest.mark.parametrize("resolution_failure_ack", [False, True])
def test_resolution_disconnect_rejects_mismatched_attempt_id(outcome, resolution_failure_ack):
    profile = replace(
        secure_profile(), features=replace(secure_features(), target_resolution=True),
    )
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps({
            "ok": True, "target": "192.0.2.10", "attempt_id": "attempt-B",
            "disconnect_outcome": outcome,
        })),
    ])
    control = PublishedDoubletakeControl(process, profile)
    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)
    notices = []
    control.subscribe(notices.append)

    result = asyncio.run(control.request(
        BackendOperation.disconnect, target(),
        DisconnectPayload(
            attempt_id="attempt-A", resolution_failure_ack=resolution_failure_ack,
        ),
        context(), dispatch_fence=_open_fence,
    ))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible
    assert len(process.calls) == 3
    expected_suffix = ("disconnect", "192.0.2.10", "--attempt-id", "attempt-A")
    if resolution_failure_ack:
        expected_suffix += ("--resolution-failure-ack",)
    assert process.calls[-1][0].argv[3:] == expected_suffix
    assert notices == []


@pytest.mark.parametrize("payload", [EmptyPayload(), DisconnectPayload()], ids=["empty", "optionless"])
@pytest.mark.parametrize("extra_fields", [
    {},
    {"target": "192.0.2.10", "attempt_id": "attempt-B", "outcome": "active_stopped"},
    {"attempt_id": "attempt-B"},
    {"outcome": "already_retired"},
    {"target": False, "attempt_id": None, "outcome": 1},
], ids=["legacy", "complete", "attempt_only", "outcome_only", "malformed"])
def test_resolution_legacy_disconnect_preserves_ack_reply_with_extra_typed_fields(payload, extra_fields):
    profile = replace(
        secure_profile(), features=replace(secure_features(), target_resolution=True),
    )
    process = _Process([
        output(json.dumps(owned_status())),
        output(json.dumps(owned_status())),
        output(json.dumps({"ok": True, "state": "idle", **extra_fields})),
    ])
    control = PublishedDoubletakeControl(process, profile)
    assert isinstance(asyncio.run(control.handshake("owner-token", InstanceId(UUID(int=9)))), Ok)

    result = asyncio.run(control.request(
        BackendOperation.disconnect, target(), payload, context(),
        dispatch_fence=_open_fence,
    ))

    assert result == Ok(value=AckReply(
        operation="disconnect", state="idle", target="192.0.2.10",
    ))
    assert len(process.calls) == 3
    assert process.calls[-1][0].argv[3:] == ("disconnect", "192.0.2.10")


@pytest.mark.parametrize("payload_type", [ConnectPayload, CredentialPayload])
@pytest.mark.parametrize("dimension", ["width", "height"])
@pytest.mark.parametrize("value", [-2, 0, 16386, False, 2.0, 3])
def test_resolution_payload_constructors_reject_forged_dimensions(payload_type, dimension, value):
    size = Size(width=1920, height=1080)
    object.__setattr__(size, dimension, value)
    arguments = {"max_resolution": size, "attempt_id": "attempt-A"}
    if payload_type is CredentialPayload:
        arguments["value"] = "5141"

    with pytest.raises((TypeError, ValueError)):
        payload_type(**arguments)


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_type", [PublishedDoubletakeProfile, ApplicationContractProfile])
@pytest.mark.parametrize("payload_type", [ConnectPayload, CredentialPayload])
@pytest.mark.parametrize("dimension", ["width", "height"])
@pytest.mark.parametrize("value", [-2, 0, 16386, False, 2.0, 3])
async def test_resolution_control_boundary_rejects_forged_dimensions_before_argv_and_io(
    profile_type, payload_type, dimension, value,
):
    size = Size(width=1920, height=1080)
    arguments = {"max_resolution": size, "attempt_id": "attempt-A"}
    if payload_type is CredentialPayload:
        arguments["value"] = "5141"
    payload = payload_type(**arguments)
    object.__setattr__(size, dimension, value)
    profile = profile_type(
        socket_path="/run/private/control.sock",
        features=replace(secure_features(), target_resolution=True, credential_relay=True),
    )
    operation = (
        BackendOperation.submit_pairing if payload_type is CredentialPayload
        else BackendOperation.connect
    )

    command = profile.try_argv(operation, target(), payload)

    assert isinstance(command, Err)
    assert command.error.code is ErrorCode.invalid_input
    process = _Process([])
    control = PublishedDoubletakeControl(process, profile)
    if payload_type is CredentialPayload:
        result = await control.submit_credential(
            target(), payload, context(), dispatch_fence=_open_fence,
        )
        assert isinstance(result, CredentialDispatchFailure)
        assert result.dispatch_state == "no_spawn"
    else:
        result = await control.request(
            operation, target(), payload, context(), dispatch_fence=_open_fence,
        )
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.invalid_input
    assert process.calls == []


@pytest.mark.parametrize("payload_type", [ConnectPayload, CredentialPayload])
@pytest.mark.parametrize("width,height,encoded_size", [
    (2, 16384, "2x16384"), (16384, 2, "16384x2"),
])
def test_resolution_control_accepts_inclusive_dimension_bounds(payload_type, width, height, encoded_size):
    arguments = {
        "max_resolution": Size(width=width, height=height), "attempt_id": "attempt-A",
    }
    if payload_type is CredentialPayload:
        arguments["value"] = "5141"
    payload = payload_type(**arguments)
    operation = (
        BackendOperation.submit_pairing if payload_type is CredentialPayload
        else BackendOperation.connect
    )

    command = resolution_profile().try_argv(operation, target(), payload)

    assert isinstance(command, Ok)
    assert command.value.argv[5:9] == (
        "--max-resolution", encoded_size, "--attempt-id", "attempt-A",
    )


def test_resolution_no_token_preserves_auto_and_legacy_relay_argv():
    full = resolution_profile()
    no_token = replace(full, features=replace(full.features, target_resolution=False))
    base = (
        "doubletake-ctl", "-socket", "/run/private/control.sock",
        "connect", "192.0.2.10",
    )
    assert no_token.argv(BackendOperation.connect, target(), ConnectPayload()).argv == base
    assert no_token.argv(
        BackendOperation.connect, target(),
        ConnectPayload(audio=AudioPolicy(enabled=True), initial_volume=VolumeLevel(value=30)),
    ).argv == base + ("--audio", "on", "--volume", "30")
    relay = no_token.argv(
        BackendOperation.submit_pairing, target(), CredentialPayload(value="5141"),
    )
    assert relay.argv == base + ("5141",)
    assert relay.secret_indices == (5,)


def test_resolution_options_refuse_before_any_io_without_capability():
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
    result = asyncio.run(control.request(
        BackendOperation.connect, target(), payload, context(),
        dispatch_fence=_open_fence,
    ))
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.unsupported_operation
    assert process.calls == []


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


@pytest.mark.asyncio
@pytest.mark.parametrize(("wire_kind", "object_path", "member"), [
    ("status", (), "resolution_failures"),
    ("status", (), "device_ip"),
    ("status", ("streams", 0), "attempt_id"),
    ("status", ("streams", 0), "effective_width"),
    ("status", ("streams", 0), "video_height"),
    ("status", ("resolution_failures", 0), "attempt_id"),
    ("disconnect", (), "target"),
    ("disconnect", (), "attempt_id"),
    ("disconnect", (), "disconnect_outcome"),
], ids=["status-failures", "status-device", "stream-attempt", "stream-effective", "stream-video",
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
    assert result.error.detail == error


@pytest.mark.asyncio
async def test_resolution_connect_accepts_minimal_invalid_input_negative_envelope(
    resolution_control,
):
    control, process = resolution_control

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps({
        "ok": False, "state": "idle", "has_audio": False,
        "audio_muted": False, "code": "invalid_input", "error": "invalid_input",
    }), exit_code=1)]
    result = await control.request(
        BackendOperation.connect, target(),
        ConnectPayload(max_resolution=Size(width=1920, height=1080), attempt_id=ATTEMPT),
        context(), dispatch_fence=_open_fence,
    )
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.invalid_input
    assert result.error.detail == "invalid_input"


@pytest.mark.asyncio
@pytest.mark.parametrize(("response", "exit_code"), [
    ({"ok": False, "code": "invalid_input", "error": "receiver_rejected"}, 1),
    ({"ok": False, "code": "invalid_input", "error": []}, 1),
    ({"ok": False, "code": "cleanup_timeout", "error": "invalid_input"}, 1),
    ({"ok": False, "code": "invalid_input", "error": "invalid_input"}, 0),
    ({"ok": True, "code": "invalid_input", "error": "invalid_input"}, 0),
    ({"ok": False, "code": "unknown", "error": "unknown"}, 1),
    ({"ok": False, "code": "cleanup_timeout", "error": "cleanup_timeout",
      "target": "192.0.2.99", "attempt_id": ATTEMPT}, 1),
])
async def test_resolution_control_rejects_malformed_fixed_negative_envelopes(
    resolution_control, response, exit_code,
):
    control, process = resolution_control

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps(response), exit_code=exit_code)]
    payload = DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True)
    result = await control.request(
        BackendOperation.disconnect, target(), payload, context(), dispatch_fence=_open_fence,
    )
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "ok", "expected"), [
    ("active_stopped", True, "active_stopped"),
    ("failure_acknowledged", True, "failure_acknowledged"),
    ("already_retired", True, "already_retired"),
    ("attempt_mismatch", False, "cleanup_timeout"),
])
async def test_attempt_disconnect_decodes_all_exact_completion_outcomes(
    resolution_control, outcome, ok, expected,
):
    control, process = resolution_control

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps({
        "ok": ok, "state": "streaming", "has_audio": False,
        "audio_muted": False, "target": "192.0.2.10", "attempt_id": ATTEMPT,
        "disconnect_outcome": outcome,
    }), exit_code=0 if ok else 1)]
    result = await control.request(
        BackendOperation.disconnect, target(),
        DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True),
        context(), dispatch_fence=_open_fence,
    )
    if expected == "cleanup_timeout":
        assert isinstance(result, Err)
        assert result.error.code is ErrorCode.cleanup_timeout
    else:
        assert isinstance(result, Ok)
        assert isinstance(result.value, DisconnectReply)
        assert result.value.outcome == expected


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


@pytest.mark.asyncio
async def test_attempt_disconnect_requires_exact_completion_envelope(resolution_control):
    control, process = resolution_control

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps({
        "ok": True, "state": "streaming", "has_audio": False,
        "audio_muted": False, "target": "192.0.2.10", "attempt_id": ATTEMPT,
        "disconnect_outcome": "already_retired",
    }))]
    result = await control.request(
        BackendOperation.disconnect, target(),
        DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True),
        context(), dispatch_fence=_open_fence,
    )
    assert isinstance(result, Ok)
    assert isinstance(result.value, DisconnectReply)
    assert result.value.outcome == "already_retired"

    process.outputs = [output(json.dumps({
        "ok": True, "state": "streaming", "has_audio": False,
        "audio_muted": False, "target": "192.0.2.10", "attempt_id": "other",
        "disconnect_outcome": "already_retired",
    }))]
    mismatched = await control.request(
        BackendOperation.disconnect, target(),
        DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True),
        context(), dispatch_fence=_open_fence,
    )
    assert isinstance(mismatched, Err)
    assert mismatched.error.code is ErrorCode.dependency_incompatible


@pytest.mark.asyncio
@pytest.mark.parametrize(("response", "exit_code"), [
    ({"ok": True, "target": "192.0.2.10", "attempt_id": ATTEMPT,
      "outcome": "already_retired"}, 0),
    ({"ok": True, "target": "192.0.2.10", "attempt_id": ATTEMPT}, 0),
    ({"ok": False, "target": "192.0.2.10", "attempt_id": ATTEMPT}, 1),
    ({"target": "192.0.2.10", "attempt_id": ATTEMPT,
      "disconnect_outcome": "already_retired"}, 0),
    ({"ok": 0, "target": "192.0.2.10", "attempt_id": ATTEMPT,
      "disconnect_outcome": "already_retired"}, 1),
    ({"ok": True, "target": "192.0.2.99", "attempt_id": ATTEMPT,
      "disconnect_outcome": "already_retired"}, 0),
    ({"ok": True, "target": "192.0.2.10", "attempt_id": "other",
      "disconnect_outcome": "already_retired"}, 0),
    ({"ok": True, "target": "192.0.2.10", "attempt_id": ATTEMPT,
      "disconnect_outcome": "already_retired"}, 1),
    ({"ok": False, "target": "192.0.2.10", "attempt_id": ATTEMPT,
      "disconnect_outcome": "attempt_mismatch"}, 0),
    ([], 1),
], ids=["outcome-alias", "missing-success", "missing-negative", "missing-ok",
        "malformed-ok", "wrong-target", "wrong-attempt", "exit-contradicts-success",
        "exit-contradicts-negative", "malformed-object"])
async def test_attempt_disconnect_rejects_noncanonical_or_contradictory_replies(
    resolution_control, response, exit_code,
):
    control, process = resolution_control

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    process.outputs = [output(json.dumps(response), exit_code=exit_code)]
    result = await control.request(
        BackendOperation.disconnect, target(),
        DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True),
        context(), dispatch_fence=_open_fence,
    )

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [BackendOperation.connect, BackendOperation.disconnect])
@pytest.mark.parametrize("malformed_ok", [
    pytest.param(None, id="null"),
    pytest.param(0, id="integer"),
    pytest.param("false", id="string"),
    pytest.param([], id="array"),
    pytest.param({}, id="object"),
])
async def test_resolution_malformed_fixed_negative_ok_is_dependency_incompatible(
    resolution_control, operation, malformed_ok,
):
    control, process = resolution_control

    async def admitted(requested_operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    response = {
        "ok": malformed_ok, "code": "invalid_input", "error": "stale_start_options",
    }
    if operation is BackendOperation.disconnect:
        response.update(target="192.0.2.10", attempt_id=ATTEMPT)
        payload = DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True)
    else:
        payload = ConnectPayload(
            max_resolution=Size(width=1920, height=1080), attempt_id=ATTEMPT,
        )
    process.outputs = [output(json.dumps(response), exit_code=1)]
    result = await control.request(
        operation, target(), payload, context(), dispatch_fence=_open_fence,
    )

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [BackendOperation.connect, BackendOperation.disconnect])
async def test_resolution_malformed_negative_json_keeps_process_failure_classification(
    resolution_control, operation,
):
    control, process = resolution_control

    async def admitted(requested_operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    payload = (
        ConnectPayload(max_resolution=Size(width=1920, height=1080), attempt_id=ATTEMPT)
        if operation is BackendOperation.connect
        else DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True)
    )
    process.outputs = [output(b'{"ok": false,', exit_code=1)]
    result = await control.request(
        operation, target(), payload, context(), dispatch_fence=_open_fence,
    )

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.daemon_failed


_TASK7_ATTEMPT_RESPONSE_TEST = r'''package daemon

import (
	"encoding/json"
	"fmt"
	"testing"
)

func task7AttemptTrace(t *testing.T, name string, status Response, response Response) {
	t.Helper()
	statusBody, err := json.Marshal(status)
	if err != nil {
		t.Fatal(err)
	}
	statusBody = append(statusBody, '\n')
	responseBody, err := json.Marshal(response)
	if err != nil {
		t.Fatal(err)
	}
	responseBody = append(responseBody, '\n')
	responseExit := 0
	if !response.OK {
		responseExit = 1
	}
	trace, err := json.Marshal(map[string]any{
		"trace": name,
		"status_stdout": string(statusBody),
		"status_exit": 0,
		"response_stdout": string(responseBody),
		"response_exit": responseExit,
	})
	if err != nil {
		t.Fatal(err)
	}
	fmt.Printf("TRACE_JSON=%s\n", trace)
}

func TestTask7SerializedAttemptResponses(t *testing.T) {
	target := "192.0.2.10"
	attempt := "00000000-0000-4000-8000-000000000001"
	newerAttempt := "00000000-0000-4000-8000-000000000002"
	oldKey := resolutionAttemptKey{target: target, attemptID: attempt}
	daemon := resolutionTestDaemon()
	daemon.resolutionFailures[oldKey] = ResolutionFailure{
		Target: target, AttemptID: attempt, Code: "resolution_unsupported",
	}
	acknowledged := daemon.handleDisconnect(Request{
		Cmd: "disconnect", Target: target, AttemptID: attempt, ResolutionFailureAck: true,
	})
	if !acknowledged.OK || acknowledged.DisconnectOutcome != DisconnectFailureAcknowledged {
		t.Fatalf("failure acknowledgement did not complete: %+v", acknowledged)
	}
	newer := resolutionTestEntry(target, newerAttempt, make(chan struct{}))
	close(newer.streamDone)
	daemon.streams[target] = newer
	status := daemon.handleStatus()
	response := daemon.handleDisconnect(Request{
		Cmd: "disconnect", Target: target, AttemptID: attempt, ResolutionFailureAck: true,
	})
	if !response.OK || response.DisconnectOutcome != DisconnectAlreadyRetired {
		t.Fatalf("lost reply retry did not use completion evidence: %+v", response)
	}
	task7AttemptTrace(t, "lost_reply_newer_attempt", status, response)

	unknownAttempt := "00000000-0000-4000-8000-000000000099"
	unknownDaemon := resolutionTestDaemon(newer)
	unknownResponse := unknownDaemon.handleDisconnect(Request{
		Cmd: "disconnect", Target: target, AttemptID: unknownAttempt,
	})
	if unknownResponse.OK || unknownResponse.DisconnectOutcome != DisconnectAttemptMismatch {
		t.Fatalf("unknown attempt was not rejected: %+v", unknownResponse)
	}
	unknownStatus := unknownDaemon.handleStatus()
	task7AttemptTrace(t, "unknown_attempt", unknownStatus, unknownResponse)
}
'''


_TASK7_TIMEOUT_RESPONSE_TEST = r'''package daemon

import (
	"encoding/json"
	"fmt"
	"testing"
	"time"
)

func TestTask7DisconnectTimeoutProducerBodies(t *testing.T) {
	target := "192.0.2.10"
	attempt := "00000000-0000-4000-8000-000000000001"
	done := make(chan struct{})
	entry := resolutionTestEntry(target, attempt, done)
	daemon := resolutionTestDaemon(entry)
	started := time.Now()
	timeoutResponse := daemon.handleDisconnect(Request{
		Cmd: "disconnect", Target: target, AttemptID: attempt, ResolutionFailureAck: true,
	})
	handlerElapsed := time.Since(started)
	if timeoutResponse.OK || timeoutResponse.Code != "cleanup_timeout" ||
		timeoutResponse.Error != "cleanup_timeout" || timeoutResponse.Target != target ||
		timeoutResponse.AttemptID != attempt || timeoutResponse.DisconnectOutcome != "" {
		t.Fatalf("timeout response was not exact: %+v", timeoutResponse)
	}
	if handlerElapsed < 3500*time.Millisecond || handlerElapsed > 6*time.Second {
		t.Fatalf("attempt handler budget drifted: %s", handlerElapsed)
	}
	timeoutBody, err := json.Marshal(timeoutResponse)
	if err != nil {
		t.Fatal(err)
	}
	timeoutBody = append(timeoutBody, '\n')

	close(done)
	daemon.streamWorkers.Wait()
	retryResponse := daemon.handleDisconnect(Request{
		Cmd: "disconnect", Target: target, AttemptID: attempt, ResolutionFailureAck: true,
	})
	if !retryResponse.OK || retryResponse.Target != target || retryResponse.AttemptID != attempt ||
		retryResponse.DisconnectOutcome != DisconnectAlreadyRetired {
		t.Fatalf("exact retry failed: %+v", retryResponse)
	}
	retryBody, err := json.Marshal(retryResponse)
	if err != nil {
		t.Fatal(err)
	}
	retryBody = append(retryBody, '\n')

	trace, err := json.Marshal(map[string]any{
		"trace": "task7_timeout_retry_bodies",
		"handler_elapsed_ms": handlerElapsed.Milliseconds(),
		"timeout_stdout": string(timeoutBody),
		"retry_stdout": string(retryBody),
	})
	if err != nil {
		t.Fatal(err)
	}
	fmt.Printf("TRACE_JSON=%s\n", trace)
}
'''


def test_resolution_trace_fixtures_are_raw_decoder_inputs():
    status_records = json.loads((FIXTURES / "status-target-resolution-mixed.json").read_text())
    disconnect_records = json.loads((FIXTURES / "disconnect-target-resolution-replies.json").read_text())
    assert isinstance(status_records, list) and isinstance(disconnect_records, list)
    assert {record["trace"] for record in status_records} == {
        "lost_reply_newer_attempt", "unknown_attempt",
    }
    assert {record["trace"] for record in disconnect_records} == {
        "lost_reply_newer_attempt", "unknown_attempt",
    }


@pytest.mark.asyncio
async def test_resolution_trace_fixtures_feed_real_python_boundaries(tmp_path, resolution_control):
    traces = _run_task7_go_trace_test(
        tmp_path, "TestTask7SerializedAttemptResponses", _TASK7_ATTEMPT_RESPONSE_TEST,
    )
    assert {record["trace"] for record in traces} == {
        "lost_reply_newer_attempt", "unknown_attempt",
    }
    status_fixtures = {
        record["trace"]: record
        for record in json.loads((FIXTURES / "status-target-resolution-mixed.json").read_text())
    }
    disconnect_fixtures = {
        record["trace"]: record
        for record in json.loads((FIXTURES / "disconnect-target-resolution-replies.json").read_text())
    }
    control, process = resolution_control

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    for record in traces:
        status_stdout = record["status_stdout"].encode("utf-8")
        response_stdout = record["response_stdout"].encode("utf-8")
        status = json.loads(status_stdout)
        response = json.loads(response_stdout)
        assert status_fixtures[record["trace"]] == {
            "trace": record["trace"], "status": status,
        }
        assert disconnect_fixtures[record["trace"]] == {
            "trace": record["trace"], "response": response,
        }
        assert decode_status(status_stdout) == decode_status(status)
        direct = decode_disconnect(
            response_stdout, target=response["target"], attempt_id=response["attempt_id"],
        )
        assert isinstance(direct, DisconnectReply), record["trace"]
        assert direct.outcome == response["disconnect_outcome"]

        status_process = _Process([output(status_stdout, exit_code=record["status_exit"])])
        status_control = PublishedDoubletakeControl(status_process, resolution_profile())
        decoded_status = await status_control.request(
            BackendOperation.status, None, EmptyPayload(), context(),
        )
        assert isinstance(decoded_status, Ok), record["trace"]
        assert decoded_status.value == decode_status(status_stdout)

        process.outputs = [output(response_stdout, exit_code=record["response_exit"])]
        result = await control.request(
            BackendOperation.disconnect, target(),
            DisconnectPayload(
                attempt_id=response["attempt_id"], resolution_failure_ack=True,
            ),
            context(), dispatch_fence=_open_fence,
        )
        if response["disconnect_outcome"] == "attempt_mismatch":
            assert isinstance(result, Err)
            assert result.error.code is ErrorCode.cleanup_timeout
        else:
            assert isinstance(result, Ok)
            assert result.value == direct


@pytest.mark.asyncio
async def test_resolution_disconnect_timeout_budget_is_nested(tmp_path, monkeypatch):
    traces = _run_task7_go_trace_test(
        tmp_path, "TestTask7DisconnectTimeoutProducerBodies", _TASK7_TIMEOUT_RESPONSE_TEST,
    )
    assert len(traces) == 1
    trace = traces[0]
    assert 3500 <= trace["handler_elapsed_ms"] <= 6000
    timeout_stdout = trace["timeout_stdout"].encode("utf-8")
    retry_stdout = trace["retry_stdout"].encode("utf-8")
    timeout_response = json.loads(timeout_stdout)
    retry_response = json.loads(retry_stdout)
    assert timeout_response["ok"] is False
    assert timeout_response["code"] == "cleanup_timeout"
    assert timeout_response["error"] == "cleanup_timeout"
    assert timeout_response["target"] == target().canonical_host
    assert timeout_response["attempt_id"] == ATTEMPT
    assert "disconnect_outcome" not in timeout_response
    assert retry_response["ok"] is True
    assert retry_response["target"] == target().canonical_host
    assert retry_response["attempt_id"] == ATTEMPT
    assert retry_response["disconnect_outcome"] == "already_retired"

    executable_directory = tmp_path / "doubletake-bin"
    executable_directory.mkdir()
    marker = tmp_path / "first-disconnect-started"
    executable = executable_directory / "doubletake-ctl"
    executable.write_text(
        f"#!{sys.executable}\n"
        "# private test-only shim: doubletake-ctl\n"
        "# fake_doubletake.py is a test-owned process stub\n"
        "import pathlib, sys, time\n"
        f"marker = pathlib.Path({str(marker)!r})\n"
        f"timeout_stdout = {timeout_stdout!r}\n"
        f"retry_stdout = {retry_stdout!r}\n"
        "if marker.exists():\n"
        "    sys.stdout.buffer.write(retry_stdout)\n"
        "else:\n"
        "    marker.write_text('started', encoding='ascii')\n"
        "    time.sleep(1.15)\n"
        "    time.sleep(4.10)\n"
        "    sys.stdout.buffer.write(timeout_stdout)\n"
        "    sys.exit(1)\n",
        encoding="utf-8",
    )
    executable.chmod(0o755)
    monkeypatch.setenv(
        "PATH", f"{executable_directory}{os.pathsep}{os.environ.get('PATH', '')}",
    )

    class ExtendedDeadlineRunner(LinuxProcessRunner):
        def __init__(self):
            super().__init__()
            self.calls = []

        async def run(self, spec, timeout, stdin=None):
            self.calls.append((spec, timeout, stdin))
            return await super().run(spec, timeout=10.0, stdin=stdin)

    process = ExtendedDeadlineRunner()
    profile = replace(
        secure_profile(), features=replace(secure_features(), target_resolution=True),
    )
    control = PublishedDoubletakeControl(process, profile, timeout=5.0)

    async def admitted(operation, receiver, fence):
        return Ok(value=None)

    control._revalidate_ownership = admitted
    payload = DisconnectPayload(attempt_id=ATTEMPT, resolution_failure_ack=True)
    started = asyncio.get_running_loop().time()
    first = await control.request(
        BackendOperation.disconnect, target(), payload, context(), dispatch_fence=_open_fence,
    )
    elapsed = asyncio.get_running_loop().time() - started
    assert isinstance(first, Err), first
    assert first.error.code is ErrorCode.daemon_failed, (elapsed, first, process.calls)
    assert first.error.detail is None
    assert 4.7 <= elapsed < 6.0
    assert len(process.calls) == 1
    assert process.calls[0][1] == 5.0
    assert process.calls[0][0].argv[-3:-1] == ("--attempt-id", ATTEMPT)

    second = await control.request(
        BackendOperation.disconnect, target(), payload, context(), dispatch_fence=_open_fence,
    )
    assert isinstance(second, Ok)
    assert isinstance(second.value, DisconnectReply)
    assert second.value.target == target().canonical_host
    assert second.value.attempt_id == ATTEMPT
    assert second.value.outcome == "already_retired"
    assert len(process.calls) == 2
    assert process.calls[1][0].argv[-3:-1] == ("--attempt-id", ATTEMPT)

def test_target_resolution_survives_composition_capability_derivation():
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
        features, Launcher(),
        proof, SimpleNamespace(physical_inventory_available=True), None,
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
        features, UnavailableLauncher(),
        proof, SimpleNamespace(physical_inventory_available=True), None,
    )
    assert denied.target_resolution is True
    assert denied.owned_daemon_control is False


def test_resolution_payloads_reject_invalid_types_and_correlations():
    resolution = Size(width=1920, height=1080)
    odd = Size(width=1921, height=1080)
    attempt = "00000000-0000-4000-8000-000000000001"
    with pytest.raises((TypeError, ValueError)):
        ConnectPayload(max_resolution=object(), attempt_id=attempt)
    with pytest.raises((TypeError, ValueError)):
        ConnectPayload(max_resolution=odd, attempt_id=attempt)
    with pytest.raises((TypeError, ValueError)):
        ConnectPayload(max_resolution=resolution)
    with pytest.raises((TypeError, ValueError)):
        ConnectPayload(attempt_id=attempt)
    with pytest.raises((TypeError, ValueError)):
        ConnectPayload(max_resolution=resolution, attempt_id="bad id")
    with pytest.raises((TypeError, ValueError)):
        CredentialPayload(value="5141", max_resolution=resolution)
    assert CredentialPayload(value="5141", attempt_id=attempt).attempt_id == attempt
    with pytest.raises((TypeError, ValueError)):
        CredentialPayload(value="5141", attempt_id=1)
    with pytest.raises((TypeError, ValueError)):
        DisconnectPayload(resolution_failure_ack=1)
    with pytest.raises((TypeError, ValueError)):
        DisconnectPayload(resolution_failure_ack=True)
    with pytest.raises((TypeError, ValueError)):
        DisconnectPayload(attempt_id="bad id")
    assert DisconnectPayload() == DisconnectPayload(
        attempt_id=None, resolution_failure_ack=False,
    )


def test_resolution_credential_argv_keeps_secret_last_and_redaction_exact():
    profile = resolution_profile()
    attempt = "00000000-0000-4000-8000-000000000001"
    cap_only = profile.argv(
        BackendOperation.submit_pairing, target(),
        CredentialPayload(
            value="5141", max_resolution=Size(width=1920, height=1080),
            attempt_id=attempt,
        ),
    )
    assert cap_only.argv == (
        "doubletake-ctl", "-socket", profile.socket_path, "connect", "192.0.2.10",
        "--max-resolution", "1920x1080", "--attempt-id", attempt, "5141",
    )
    assert cap_only.secret_indices == (9,)
    assert cap_only.redacted_argv[-1] == "<redacted>"
    full = profile.argv(
        BackendOperation.submit_pairing, target(),
        CredentialPayload(
            value="5141", audio=AudioPolicy(enabled=True),
            initial_volume=VolumeLevel(value=30),
            max_resolution=Size(width=1920, height=1080), attempt_id=attempt,
        ),
    )
    assert full.secret_indices == (13,)
    assert full.redacted_argv[-1] == "<redacted>"
    assert "5141" not in repr(full)


@pytest.mark.asyncio
async def test_resolution_mutations_preserve_dispatch_and_daemon_authority_fences():
    stages = (
        "missing_authority", "missing_fence", "stale_target", "rejected_owner",
        "changed_owner", "late_owner", "valid",
    )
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
            ConnectPayload(
                max_resolution=Size(width=1920, height=1080),
                attempt_id="00000000-0000-4000-8000-000000000001",
            ),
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
