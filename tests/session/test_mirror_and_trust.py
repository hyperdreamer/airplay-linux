from __future__ import annotations

from dataclasses import replace
from uuid import UUID

import pytest

from virtual_scenarios import settle as settle_resources

from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.messages import (
    EffectEvent,
    FailurePayload,
    Forget,
    Pair,
    Retry,
    RetryAudio,
    RetryRevocation,
    SetMuted,
    Start,
    Stop,
    SubmitPairing,
    TransportEvent,
    TransportEventKind,
)
from airplay_linux.domain.operations import (
    ChallengeId,
    InstanceId,
    OperationContext,
    OperationId,
    PairingResult,
    SensitiveText,
    StreamHandle,
)
from airplay_linux.domain.resources import (
    AudioPolicy, Err, ErrorCode, MirrorVideoPolicy, Mode, Ok, SessionPhase, Size,
    StartRequest, TransportState, TrustState,
)
from airplay_linux.session.mirror import build_lifecycle_handlers
from airplay_linux.session.testing import SessionRig
from airplay_linux.testing.adapters import Deferred
from airplay_linux.testing.builders import physical, target


async def _online_rig() -> tuple[SessionRig, object]:
    rig = SessionRig(build_lifecycle_handlers)
    destination = target()
    rig.discovery.add_target(destination)
    rig.capture.add_physical(physical())
    await rig.settle()
    return rig, destination


async def _start_mirror(
    rig: SessionRig, destination: object, *, audio: AudioPolicy | None = None,
) -> None:
    completion: Deferred[object] = Deferred()
    rig.transport.queue_result("start_stream", completion)
    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(
                mode=Mode.MIRROR,
                source=physical(),
                audio=audio if audio is not None else AudioPolicy(),
            ),
        )
    )
    await rig.settle()
    state = rig.manager.snapshot(destination.receiver_id)
    assert state.transport_lease_id is not None
    assert state.operation_id is not None
    completion.resolve(
        Ok(
            value=StreamHandle(
                receiver_id=destination.receiver_id,
                endpoint_generation=destination.endpoint_generation,
                endpoint_fingerprint=destination.endpoint_fingerprint,
                backend_stream_id="stream-test",
                daemon_instance_uuid=InstanceId(UUID(int=9)),
                lease_id=state.transport_lease_id,
                start_operation_id=state.operation_id,
            )
        )
    )
    await rig.settle()


@pytest.mark.asyncio
async def test_standalone_mirror_resolution_refusal_releases_exact_lease():
    from airplay_linux.session.engine import SessionManager

    rig, destination = await _online_rig()
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    rig.deps = replace(rig.deps, mirror_video_policy=policy)
    for subscription in rig.manager._subscriptions:
        subscription.close()
    rig.manager = SessionManager(rig.deps, build_lifecycle_handlers(rig.deps))
    await _start_mirror(rig, destination, audio=AudioPolicy(enabled=False))
    before = rig.manager.snapshot(destination.receiver_id)
    rig.transport.emit(TransportEvent(
        kind=TransportEventKind.failed, receiver_id=destination.receiver_id, stream=before.stream,
        endpoint_fingerprint=destination.endpoint_fingerprint,
        endpoint_generation=destination.endpoint_generation,
        daemon_instance_uuid=before.stream.daemon_instance_uuid,
        context=replace(rig.manager.context(destination.receiver_id).operation(),
                        operation_id=before.stream.start_operation_id,
                        transport_lease_id=before.stream.lease_id),
        payload=FailurePayload(diagnostic=diagnostic(ErrorCode.unsupported_mode)),
    ))
    await settle_resources(rig)
    failed = rig.manager.snapshot(destination.receiver_id)
    assert failed.intent_active and failed.transport is TransportState.Failed
    assert failed.last_error.code is ErrorCode.unsupported_mode
    assert failed.next_retry_at is None and not failed.cleanup_pending
    assert failed.stream is None
    releases = rig.transport.journal.calls("transport.stop_stream")
    assert len(releases) == 1
    assert releases[0]["handle"]["lease_id"] == before.stream.lease_id
    assert releases[0]["handle"]["start_operation_id"] == before.stream.start_operation_id
    await rig.manager.dispatch(Retry(receiver_id=destination.receiver_id))
    await settle_resources(rig)
    assert rig.manager.snapshot(destination.receiver_id).transport is TransportState.Streaming
    starts = rig.transport.journal.calls("transport.start_stream")
    assert len(starts) == 2
    assert all(call["mirror_video_policy"] == {"max_size": {"width": 1920, "height": 1080}} for call in starts)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [None, Size(width=1280, height=720)], ids=["auto", "capped"])
async def test_mirror_video_size_tracks_only_current_successful_lease(size):
    from airplay_linux.domain.messages import EmptyPayload, TransportEvent, TransportEventKind
    from airplay_linux.session.engine import SessionManager

    rig, destination = await _online_rig()
    if size is not None:
        rig.deps = replace(rig.deps, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1920, height=1080)))
        for subscription in rig.manager._subscriptions:
            subscription.close()
        rig.manager = SessionManager(rig.deps, build_lifecycle_handlers(rig.deps))
    completion = Deferred()
    rig.transport.queue_result("start_stream", completion)
    await rig.manager.dispatch(Start(receiver_id=destination.receiver_id, request=StartRequest(
        mode=Mode.MIRROR, source=physical(), audio=AudioPolicy(enabled=False),
    )))
    await settle_resources(rig)
    pending = rig.manager.snapshot(destination.receiver_id)
    assert pending.mirror_video_size is None
    stream = StreamHandle(
        receiver_id=destination.receiver_id, endpoint_generation=destination.endpoint_generation,
        endpoint_fingerprint=destination.endpoint_fingerprint, backend_stream_id="telemetry-current",
        daemon_instance_uuid=InstanceId(UUID(int=9)), lease_id=pending.transport_lease_id,
        start_operation_id=pending.operation_id, video_size=size,
    )
    completion.resolve(Ok(value=stream))
    await settle_resources(rig)
    assert rig.manager.snapshot(destination.receiver_id).mirror_video_size == size
    operation = replace(rig.manager.context(destination.receiver_id).operation(), operation_id=stream.start_operation_id)
    stale = TransportEvent(
        kind=TransportEventKind.ready, receiver_id=destination.receiver_id, stream=stream,
        endpoint_fingerprint=stream.endpoint_fingerprint, endpoint_generation=stream.endpoint_generation,
        daemon_instance_uuid=stream.daemon_instance_uuid, context=operation, payload=EmptyPayload(),
    )
    stop = Deferred()
    rig.transport.queue_result("stop_stream", stop)
    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await settle_resources(rig)
    assert rig.manager.snapshot(destination.receiver_id).mirror_video_size is None
    rig.transport.emit(stale)
    await settle_resources(rig)
    assert rig.manager.snapshot(destination.receiver_id).mirror_video_size is None
    stop.resolve(Ok(value=None))
    await settle_resources(rig)
    assert not rig.manager.context(destination.receiver_id)._mirror_ready_by_lease
    assert rig.manager.snapshot(destination.receiver_id).mirror_video_size is None


@pytest.mark.asyncio
async def test_retry_audio_can_resolve_pre_video_audio_decision() -> None:
    rig, destination = await _online_rig()
    rig.audio.queue_result("check", Err(error=diagnostic(ErrorCode.audio_unavailable)))
    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(mode=Mode.MIRROR, source=physical()),
        )
    )
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).intent_stage.value == "audio_decision"

    completion: Deferred[object] = Deferred()
    rig.audio.queue_result("check", Ok(value=None))
    rig.transport.queue_result("start_stream", completion)
    await rig.manager.dispatch(RetryAudio(receiver_id=destination.receiver_id))
    await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert state.transport is not None
    assert state.operation_id is not None
    assert state.transport_lease_id is not None
    completion.resolve(
        Ok(
            value=StreamHandle(
                receiver_id=destination.receiver_id,
                endpoint_generation=destination.endpoint_generation,
                endpoint_fingerprint=destination.endpoint_fingerprint,
                backend_stream_id="stream-retry-audio",
                daemon_instance_uuid=InstanceId(UUID(int=9)),
                lease_id=state.transport_lease_id,
                start_operation_id=state.operation_id,
            )
        )
    )
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).stream is not None


@pytest.mark.asyncio
async def test_disabled_audio_skips_probe_and_starts_video_only() -> None:
    rig, destination = await _online_rig()
    completion: Deferred[object] = Deferred()
    rig.transport.queue_result("start_stream", completion)
    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(
                mode=Mode.MIRROR,
                source=physical(),
                audio=AudioPolicy(enabled=False),
            ),
        )
    )
    await rig.settle()

    assert "audio_probe.check" not in rig.audio.journal.names()
    state = rig.manager.snapshot(destination.receiver_id)
    assert state.operation_id is not None
    completion.resolve(
        Ok(
            value=StreamHandle(
                receiver_id=destination.receiver_id,
                endpoint_generation=destination.endpoint_generation,
                endpoint_fingerprint=destination.endpoint_fingerprint,
                backend_stream_id="stream-no-audio",
                daemon_instance_uuid=InstanceId(UUID(int=9)),
                lease_id=state.transport_lease_id,
                start_operation_id=state.operation_id,
            )
        )
    )
    await rig.settle()

    assert rig.manager.snapshot(destination.receiver_id).stream is not None


@pytest.mark.asyncio
async def test_mirror_rejects_a_substituted_physical_connector() -> None:
    rig, destination = await _online_rig()
    substituted = physical("HDMI-1")
    rig.capture.queue_result("select", Ok(value=substituted))
    rig.capture.queue_result("verify", Ok(value=None))

    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(mode=Mode.MIRROR, source=physical()),
        )
    )
    await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert "transport.start_stream" not in rig.transport.journal.names()
    assert rig.capture.released == [substituted]
    assert state.stream is None
    assert state.last_error is not None
    assert state.last_error.code is ErrorCode.unsupported_source


@pytest.mark.asyncio
async def test_mirror_uses_only_physical_capture_and_does_not_create_a_display() -> None:
    rig, destination = await _online_rig()
    await _start_mirror(rig, destination)

    state = rig.manager.snapshot(destination.receiver_id)
    assert "display.create" not in rig.display.journal.names()
    assert state.physical_source == physical()
    assert state.stream is not None
    assert state.phase is SessionPhase.Mirroring


@pytest.mark.asyncio
async def test_pairing_can_complete_without_an_output_and_keeps_session_generation() -> None:
    rig, destination = await _online_rig()

    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    pairing = rig.manager.snapshot(destination.receiver_id)
    assert pairing.challenge is not None
    assert pairing.trust is TrustState.Pairing
    generation = pairing.session_generation

    await rig.manager.dispatch(
        SubmitPairing(
            receiver_id=destination.receiver_id,
            challenge_id=pairing.challenge.challenge_id,
            value=SensitiveText("1234"),
        )
    )
    await rig.settle()

    trusted = rig.manager.snapshot(destination.receiver_id)
    assert trusted.challenge is None
    assert trusted.trust is TrustState.Trusted
    assert trusted.session_generation == generation
    assert trusted.display_handle is None
    assert trusted.stream is None


@pytest.mark.asyncio
async def test_stale_trusted_completion_cannot_commit_trust() -> None:
    rig, destination = await _online_rig()

    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    challenge = rig.manager.snapshot(destination.receiver_id).challenge
    assert challenge is not None

    rig.manager.ingest(
        EffectEvent(
            receiver_id=destination.receiver_id,
            operation_id=challenge.operation_id,
            session_generation=challenge.session_generation + 1,
            kind="trust:pairing_submit",
            result=Ok(value=PairingResult(kind="Trusted", credential_ref=None, diagnostic=None)),
            resource=None,
        )
    )
    await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert state.trust is TrustState.CleanupRequired
    assert state.challenge is None


@pytest.mark.asyncio
async def test_muted_state_changes_only_after_transport_confirmation() -> None:
    rig, destination = await _online_rig()
    await _start_mirror(rig, destination)
    stream = rig.manager.snapshot(destination.receiver_id).stream
    assert stream is not None

    await rig.manager.dispatch(SetMuted(receiver_id=destination.receiver_id, muted=True))
    await rig.settle()

    assert rig.transport.muted[stream.lease_id] is True
    assert rig.manager.snapshot(destination.receiver_id).muted is True


@pytest.mark.asyncio
async def test_stale_challenge_submission_is_ignored() -> None:
    rig, destination = await _online_rig()

    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    before = rig.manager.snapshot(destination.receiver_id)
    assert before.challenge is not None

    await rig.manager.dispatch(
        SubmitPairing(
            receiver_id=destination.receiver_id,
            challenge_id=ChallengeId(UUID(int=999999)),
            value=SensitiveText("1234"),
        )
    )
    await rig.settle()

    after = rig.manager.snapshot(destination.receiver_id)
    assert after.challenge == before.challenge
    assert "pairing.submit_pairing" not in rig.pairing.journal.names()


@pytest.mark.asyncio
async def test_forget_is_refused_while_an_active_stream_exists() -> None:
    rig, destination = await _online_rig()
    await _start_mirror(rig, destination)
    before = rig.manager.snapshot(destination.receiver_id)

    await rig.manager.dispatch(Forget(receiver_id=destination.receiver_id))
    await rig.settle()

    after = rig.manager.snapshot(destination.receiver_id)
    assert after.stream == before.stream
    assert "pairing.forget_trust" not in rig.pairing.journal.names()


@pytest.mark.asyncio
async def test_cancel_during_portal_selection_releases_late_source() -> None:
    rig, destination = await _online_rig()
    selected: Deferred[object] = Deferred()
    rig.capture.queue_result("select", selected)

    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(mode=Mode.MIRROR, source=physical()),
        )
    )
    await rig.settle()
    assert not selected.resolved

    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()
    selected.resolve(Ok(value=physical()))
    await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert rig.capture.released == [physical()]
    assert state.stream is None
    assert "transport.start_stream" not in rig.transport.journal.names()


@pytest.mark.asyncio
async def test_stop_cancels_pairing_begin_that_has_not_returned_a_challenge() -> None:
    rig, destination = await _online_rig()
    begin: Deferred[object] = Deferred()
    rig.pairing.queue_result("begin_pairing", begin)

    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).trust is TrustState.Pairing

    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()
    assert "pairing.cancel_pairing" in rig.pairing.journal.names()
    cancel = next(
        entry for name, entry in rig.pairing.journal.entries
        if name == "pairing.cancel_pairing"
    )
    assert cancel["challenge_id"] is None

    logged_context = rig.pairing.journal.entries[0][1]["context"]
    begin_context = OperationContext(
        operation_id=OperationId(logged_context["operation_id"]),
        session_generation=logged_context["session_generation"],
        endpoint_generation=logged_context["endpoint_generation"],
        transport_lease_id=None,
        trust_generation=logged_context["trust_generation"],
    )
    late_challenge = rig.pairing.script_challenge(destination, begin_context)
    begin.resolve(Ok(value=late_challenge))
    await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert state.challenge is None
    assert state.trust is TrustState.Untrusted


@pytest.mark.asyncio
async def test_pair_is_rejected_while_ordered_cleanup_is_pending() -> None:
    rig, destination = await _online_rig()
    await _start_mirror(rig, destination)
    release: Deferred[object] = Deferred()
    rig.capture.queue_result("release", release)

    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).cleanup_pending

    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()

    assert "pairing.begin_pairing" not in rig.pairing.journal.names()
    assert rig.manager.snapshot(destination.receiver_id).trust is not TrustState.Pairing

    release.resolve(Ok(value=None))
    await rig.settle()


@pytest.mark.asyncio
async def test_stop_cancels_pairing_before_reporting_available() -> None:
    rig, destination = await _online_rig()
    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).challenge is not None

    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert state.trust is TrustState.Untrusted
    assert state.challenge is None
    assert state.phase is SessionPhase.Available
    assert "pairing.cancel_pairing" in rig.pairing.journal.names()


@pytest.mark.asyncio
async def test_failed_pairing_cancellation_locks_trust_until_revocation_retry() -> None:
    rig, destination = await _online_rig()
    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    rig.pairing.queue_result(
        "cancel_pairing", Err(error=diagnostic(ErrorCode.cleanup_timeout)),
    )

    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()
    blocked = rig.manager.snapshot(destination.receiver_id)
    assert blocked.trust is TrustState.CleanupRequired
    assert blocked.phase is SessionPhase.TrustCleanupRequired

    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()
    still_blocked = rig.manager.snapshot(destination.receiver_id)
    assert still_blocked.session_generation == blocked.session_generation
    assert still_blocked.trust is TrustState.CleanupRequired

    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    assert rig.pairing.journal.names().count("pairing.begin_pairing") == 1

    await rig.manager.dispatch(RetryRevocation(receiver_id=destination.receiver_id))
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).trust is TrustState.Untrusted


@pytest.mark.asyncio
async def test_pairing_expiry_waits_for_backend_cancellation() -> None:
    rig, destination = await _online_rig()
    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    cancellation: Deferred[object] = Deferred()
    rig.pairing.queue_result("cancel_pairing", cancellation)

    rig.scheduler.advance(120.0)
    await rig.settle()
    expired = rig.manager.snapshot(destination.receiver_id)
    assert expired.trust is TrustState.RevocationPending
    assert expired.challenge is None
    assert not cancellation.resolved

    cancellation.resolve(Ok(value=None))
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).trust is TrustState.Untrusted


@pytest.mark.asyncio
async def test_pairing_rejects_three_invalid_submissions() -> None:
    rig, destination = await _online_rig()
    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()

    for _ in range(3):
        challenge = rig.manager.snapshot(destination.receiver_id).challenge
        assert challenge is not None
        await rig.manager.dispatch(
            SubmitPairing(
                receiver_id=destination.receiver_id,
                challenge_id=challenge.challenge_id,
                value=SensitiveText(""),
            )
        )
        await rig.settle()

    state = rig.manager.snapshot(destination.receiver_id)
    assert state.challenge is None
    assert state.trust is TrustState.Untrusted
    assert state.last_error is not None
    assert state.last_error.code is ErrorCode.receiver_rejected


@pytest.mark.asyncio
async def test_forget_retires_pairing_challenge_before_backend_confirmation() -> None:
    rig, destination = await _online_rig()
    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    forgotten: Deferred[object] = Deferred()
    rig.pairing.queue_result("forget_trust", forgotten)

    await rig.manager.dispatch(Forget(receiver_id=destination.receiver_id))
    await rig.settle()
    pending = rig.manager.snapshot(destination.receiver_id)
    assert pending.challenge is None
    assert pending.trust is TrustState.RevocationPending

    forgotten.resolve(Ok(value=None))
    await rig.settle()
    assert rig.manager.snapshot(destination.receiver_id).trust is TrustState.Untrusted


@pytest.mark.asyncio
async def test_late_trusted_pairing_with_failed_compensation_blocks_trust() -> None:
    rig, destination = await _online_rig()
    await rig.manager.dispatch(Pair(receiver_id=destination.receiver_id))
    await rig.settle()
    challenge = rig.manager.snapshot(destination.receiver_id).challenge
    assert challenge is not None
    submission: Deferred[object] = Deferred()
    rig.pairing.queue_result("submit_pairing", submission)

    await rig.manager.dispatch(
        SubmitPairing(
            receiver_id=destination.receiver_id,
            challenge_id=challenge.challenge_id,
            value=SensitiveText("1234"),
        )
    )
    await rig.settle()
    await rig.manager.dispatch(Stop(receiver_id=destination.receiver_id))
    await rig.settle()
    rig.pairing.queue_result(
        "revoke_trust", Err(error=diagnostic(ErrorCode.cleanup_timeout)),
    )

    submission.resolve(
        PairingResult(kind="Trusted", credential_ref=None, diagnostic=None),
    )
    await rig.settle()
    state = rig.manager.snapshot(destination.receiver_id)
    assert state.trust is TrustState.CleanupRequired
    assert state.phase is SessionPhase.TrustCleanupRequired


@pytest.mark.asyncio
async def test_desktop_capture_needs_no_local_source_and_records_the_captured_one() -> None:
    """Mirror delegates capture to the backend and reports what it captured."""
    rig, destination = await _online_rig()
    completion: Deferred[object] = Deferred()
    rig.transport.queue_result("start_stream", completion)
    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(
                mode=Mode.MIRROR, source=None, audio=AudioPolicy(enabled=False),
            ),
        )
    )
    await rig.settle()

    # No local acquisition and no local verification: the backend owns the session.
    assert "capture.select" not in rig.capture.journal.names()
    assert "capture.verify" not in rig.capture.journal.names()
    started = rig.transport.journal.calls("transport.start_stream")[-1]
    assert started["source"] is None

    state = rig.manager.snapshot(destination.receiver_id)
    completion.resolve(
        Ok(
            value=StreamHandle(
                receiver_id=destination.receiver_id,
                endpoint_generation=destination.endpoint_generation,
                endpoint_fingerprint=destination.endpoint_fingerprint,
                backend_stream_id="stream-desktop",
                daemon_instance_uuid=InstanceId(UUID(int=9)),
                lease_id=state.transport_lease_id,
                start_operation_id=state.operation_id,
                source_connector="DP-1",
            )
        )
    )
    await rig.settle()

    after = rig.manager.snapshot(destination.receiver_id)
    assert after.stream is not None
    assert after.physical_source is not None
    assert after.physical_source.connector == "DP-1"


@pytest.mark.asyncio
async def test_desktop_capture_records_the_captured_connector_on_the_start_path() -> None:
    """Audio-enabled starts run through the reconnect owner's continuation."""
    rig, destination = await _online_rig()
    completion: Deferred[object] = Deferred()
    rig.transport.queue_result("start_stream", completion)
    await rig.manager.dispatch(
        Start(
            receiver_id=destination.receiver_id,
            request=StartRequest(mode=Mode.MIRROR, source=None, audio=AudioPolicy()),
        )
    )
    await rig.settle()

    started = rig.transport.journal.calls("transport.start_stream")[-1]
    assert started["source"] is None
    state = rig.manager.snapshot(destination.receiver_id)
    completion.resolve(
        Ok(
            value=StreamHandle(
                receiver_id=destination.receiver_id,
                endpoint_generation=destination.endpoint_generation,
                endpoint_fingerprint=destination.endpoint_fingerprint,
                backend_stream_id="stream-desktop-audio",
                daemon_instance_uuid=InstanceId(UUID(int=9)),
                lease_id=state.transport_lease_id,
                start_operation_id=state.operation_id,
                source_connector="DP-3",
            )
        )
    )
    await rig.settle()

    after = rig.manager.snapshot(destination.receiver_id)
    assert after.stream is not None
    assert after.physical_source is not None
    assert after.physical_source.connector == "DP-3"


@pytest.mark.asyncio
async def test_credential_dismissal_suppresses_reopening_and_preserves_start_and_trust(tmp_path):
    from test_lifecycle_regressions import credential_rig
    from airplay_linux.domain.messages import CredentialRequestPayload, DismissCredentialPrompt
    h = await credential_rig(tmp_path)
    before = h.rig.manager.snapshot(h.destination.receiver_id)
    assert before.credential_prompt is not None
    await h.rig.manager.dispatch(DismissCredentialPrompt(
        receiver_id=h.destination.receiver_id,
        challenge_id=before.credential_prompt.challenge.challenge_id,
    ))
    h.rig.manager.ingest(h.event)
    await settle_resources(h.rig)
    dismissed = h.rig.manager.snapshot(h.destination.receiver_id)
    assert dismissed.credential_prompt is None
    assert dismissed.operation_id == before.operation_id
    assert dismissed.transport_lease_id == before.transport_lease_id
    assert dismissed.trust_generation == before.trust_generation
    assert dismissed.trust == before.trust
    assert len(h.rig.transport.journal.calls("transport.dismiss_credential_prompt")) == 1
    h.rig.manager.ingest(replace(h.event, payload=CredentialRequestPayload(
        request=h.event.payload.request, lifecycle="ended", reason="row_ended",
    )))
    h.rig.manager.ingest(replace(h.event, payload=replace(
        h.event.payload, request=replace(h.event.payload.request, generation=2),
    )))
    await settle_resources(h.rig)
    assert h.rig.manager.snapshot(h.destination.receiver_id).credential_prompt is not None
    h.pending.resolve(Ok(value=h.handle))
    await settle_resources(h.rig)


@pytest.mark.asyncio
@pytest.mark.parametrize("status_kind", ["error", "absent", "connecting", "duplicate"])
async def test_credential_status_is_owner_wrapped_and_has_one_bounded_report(tmp_path, status_kind):
    from test_lifecycle_regressions import credential_rig, credential_status, submit_credential
    from airplay_linux.domain.relay import Submitted
    h = await credential_rig(tmp_path, installed=True)
    result = (Err(error=diagnostic(ErrorCode.transport_failed)) if status_kind == "error"
              else credential_status(h, None if status_kind == "absent" else "connecting",
                                     duplicate=status_kind == "duplicate"))
    h.rig.transport.queue_result("read_credential_status", result)
    await submit_credential(h, Ok(value=Submitted(reply_at=0.0, accepted=False, post_dispatch_error=None)))
    if status_kind == "connecting":
        assert h.rig.manager.snapshot(h.destination.receiver_id).credential_prompt.report is None
        h.rig.scheduler.advance(20.0)
        await settle_resources(h.rig)
    state = h.rig.manager.snapshot(h.destination.receiver_id)
    if status_kind in ("error", "duplicate"):
        assert h.coordinator.markers[0].state == "watching"
        assert state.last_error is not None
    else:
        assert state.credential_prompt.report == "not_observed_streaming"
        assert h.coordinator.markers[0].state == "retired"
