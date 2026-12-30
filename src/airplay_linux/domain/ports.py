"""Adapter boundaries; failures return sanitized domain results, never exceptions."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Protocol, TypeAlias
from uuid import UUID

from airplay_linux.domain.resources import MirrorVideoPolicy

if TYPE_CHECKING:
    from airplay_linux.backend.contract import StatusReply
    from airplay_linux.process.procfs import TerminationEvidence

    from .identity import ReceiverId, ReceiverTarget, ReceiverView
    from .messages import (
        Command,
        CommandReceipt,
        DiscoveryEvent,
        DisplayEvent,
        ResourceEvent,
        TransportEvent,
    )
    from .operations import (
        ChallengeId,
        DisplayHandle,
        InstanceId,
        OpaqueBackendToken,
        OpaqueCredentialRef,
        OpaqueProvisionalCredentialRef,
        OperationContext,
        OperationId,
        OwnerId,
        PairingChallenge,
        PairingResult,
        ProcessIdentity,
        SensitiveText,
        StreamHandle,
    )
    from .records import (
        ActivityEvent,
        CredentialRecoveryMarker,
        NoSpawnRetirement,
        OwnedDaemonReadinessEvidence,
        ReleaseAttempt,
        ReleaseEvidence,
        TerminalReplyRetirement,
        AudioStartReceipt,
        DaemonCleanupIntent,
        DaemonRecord,
        LaunchReceipt,
        SupervisorReleaseIntent,
        OwnershipRecord,
        RecoveryItem,
        SavedReceiver,
        SessionSnapshot,
    )
    from .relay import NoReply, PendingStartCleanupOwner, Submitted
    from .resources import (
        AudioPolicy,
        CaptureSource,
        Diagnostic,
        PhysicalMonitorSource,
        ReceiverCapabilities,
        Result,
        Size,
        VolumeLevel,
        NoReplyReason,
    )


class Clock(Protocol):
    def now(self) -> float: ...


class CancelHandle(Protocol):
    def cancel(self) -> None: ...


class Scheduler(Protocol):
    def call_at(self, when: float, callback: Callable[[], None]) -> CancelHandle: ...


class IdFactory(Protocol):
    def new(self) -> UUID: ...


class Subscription(Protocol):
    def close(self) -> None: ...


class DiscoveryPort(Protocol):
    async def start(self) -> Result[None]: ...

    async def refresh(self) -> Result[None]: ...

    def current(self, receiver_id: ReceiverId) -> ReceiverView | None: ...

    def subscribe(self, callback: Callable[[DiscoveryEvent], None]) -> Subscription: ...

    async def close(self) -> None: ...


class CapturePort(Protocol):
    async def list_physical(self) -> Result[tuple[PhysicalMonitorSource, ...]]: ...

    async def select(self, connector: str) -> Result[PhysicalMonitorSource]: ...

    async def verify(self, source: PhysicalMonitorSource) -> Result[None]: ...

    async def release(self, source: PhysicalMonitorSource) -> Result[None]:
        """Idempotently close this exact portal session after stream release.

        Stale successful selections also require release.
        """
        ...


class TransportPort(Protocol):
    """Verify target freshness immediately before backend I/O, including retries."""

    def update_target(self, target: ReceiverTarget | None, receiver_id: ReceiverId) -> None: ...

    async def query_modes(
        self, target: ReceiverTarget, context: OperationContext,
    ) -> Result[ReceiverCapabilities | None]: ...

    async def start_stream(
        self, target: ReceiverTarget, source: CaptureSource | None,
        audio_policy: AudioPolicy, context: OperationContext, *,
        initial_volume: VolumeLevel | None = None,
        mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy(),
    ) -> Result[StreamHandle]: ...

    async def submit_credential(
        self,
        target: ReceiverTarget,
        value: SensitiveText,
        context: OperationContext,
        *,
        dispatch_fence: Callable[[], Result[None]],
    ) -> Result[Submitted | NoReply]: ...

    async def read_credential_status(
        self, target: ReceiverTarget, context: OperationContext,
    ) -> Result[StatusReply]: ...

    async def record_credential_marker_generation(
        self,
        target: ReceiverTarget,
        context: OperationContext,
        *,
        submission_id: OperationId,
        expected_generation: int,
        previous_generation: int,
    ) -> Result[None]: ...

    def dismiss_credential_prompt(
        self, target: ReceiverTarget, context: OperationContext,
    ) -> None: ...

    async def stop_pending_start(
        self, owner: PendingStartCleanupOwner, stop_context: OperationContext,
    ) -> Result[StreamHandle]: ...

    async def stop_stream(self, handle: StreamHandle, context: OperationContext) -> Result[None]: ...

    async def set_muted(
        self, handle: StreamHandle, muted: bool, context: OperationContext,
    ) -> Result[None]: ...

    async def start_audio(self, handle: StreamHandle, context: OperationContext) -> Result[AudioStartReceipt]: ...

    async def set_volume(
        self, handle: StreamHandle, level: VolumeLevel, context: OperationContext,
    ) -> Result[int]: ...

    async def close_audio(self, handle: StreamHandle, context: OperationContext) -> Result[None]: ...

    def subscribe(self, callback: Callable[[TransportEvent], None]) -> Subscription: ...

    async def shutdown(self) -> Result[None]: ...


class PairingPort(Protocol):
    """Implemented by the transport coordinator, the sole pairing authority."""

    async def begin_pairing(
        self, target: ReceiverTarget, context: OperationContext,
    ) -> Result[PairingChallenge]: ...

    async def submit_pairing(
        self, challenge_id: ChallengeId, value: SensitiveText, context: OperationContext,
    ) -> PairingResult: ...

    async def cancel_pairing(
        self, receiver_id: ReceiverId, challenge_id: ChallengeId | None,
        context: OperationContext,
    ) -> Result[None]: ...

    async def forget_trust(self, receiver_id: ReceiverId, context: OperationContext) -> Result[None]: ...

    async def mark_invalid(self, receiver_id: ReceiverId, context: OperationContext) -> Result[None]: ...

    async def retry_revocation(self, receiver_id: ReceiverId, context: OperationContext) -> Result[None]: ...


class CredentialStore(Protocol):
    """Backend keyring transactions; application metadata never holds secrets."""

    async def load_credential_ref(self, receiver_id: ReceiverId) -> Result[OpaqueCredentialRef | None]: ...

    async def prepare_pairing(
        self, challenge: PairingChallenge, backend_result: OpaqueBackendToken,
    ) -> Result[OpaqueProvisionalCredentialRef]: ...

    async def commit_pairing(
        self, provisional_ref: OpaqueProvisionalCredentialRef, trust_generation: int,
    ) -> Result[OpaqueCredentialRef]: ...

    async def cancel_pairing(self, challenge: PairingChallenge) -> Result[None]: ...

    async def revoke_pairing(
        self, ref_or_receiver: OpaqueProvisionalCredentialRef | ReceiverId,
    ) -> Result[None]: ...

    async def mark_invalid(self, receiver_id: ReceiverId) -> Result[None]: ...


class CredentialRecoveryMarkerStore(Protocol):
    async def read_all(self) -> Result[tuple[CredentialRecoveryMarker, ...]]: ...

    async def confirm_all_durable(self) -> Result[None]: ...

    async def for_target(self, target: str) -> Result[CredentialRecoveryMarker | None]: ...

    async def create(self, marker: CredentialRecoveryMarker) -> Result[CredentialRecoveryMarker]: ...

    async def mark_release_pending(
        self, identity: CredentialRecoveryMarker, expected_generation: int,
    ) -> Result[CredentialRecoveryMarker]: ...

    async def dismiss(
        self, identity: CredentialRecoveryMarker, expected_generation: int,
    ) -> Result[CredentialRecoveryMarker]: ...

    async def record_release_attempt(
        self, identity: CredentialRecoveryMarker, expected_generation: int, attempt: ReleaseAttempt,
    ) -> Result[CredentialRecoveryMarker]: ...

    async def record_replacement_ready(
        self, identity: CredentialRecoveryMarker, expected_generation: int,
        readiness: OwnedDaemonReadinessEvidence,
    ) -> Result[CredentialRecoveryMarker]: ...

    async def retire_no_spawn(
        self, identity: CredentialRecoveryMarker, expected_generation: int, evidence: NoSpawnRetirement,
    ) -> Result[CredentialRecoveryMarker]: ...

    async def retire_after_reply(
        self, identity: CredentialRecoveryMarker, expected_generation: int,
        evidence: TerminalReplyRetirement,
    ) -> Result[CredentialRecoveryMarker]: ...

    async def retire_after_replacement(
        self, identity: CredentialRecoveryMarker, expected_generation: int, evidence: ReleaseEvidence,
    ) -> Result[CredentialRecoveryMarker]: ...


class DisplayPort(Protocol):
    """Display events and removal use owner/helper/output identity, not endpoints."""

    async def create(
        self, receiver_id: ReceiverId, endpoint_fingerprint: str,
        size: Size, context: OperationContext,
    ) -> Result[DisplayHandle]: ...

    async def prepare_teardown(
        self, receiver_id: ReceiverId, superseded_operation_id: OperationId | None,
        context: OperationContext,
    ) -> Result[tuple[OwnerId, ...]]:
        """Fence pending creation and durably mark every admitted reservation removing.

        Do not stop helpers here. The gate also covers a deferred create with no
        owner UUID yet, so it cannot later reserve or publish an active output.
        """
        ...

    async def mark_removing(self, owner_uuid: OwnerId) -> Result[None]: ...

    async def remove(self, owner_uuid: OwnerId, context: OperationContext) -> Result[None]: ...

    async def reconcile(self) -> tuple[RecoveryItem, ...]: ...

    async def approve_orphan(
        self, owner_uuid: OwnerId, confirmed: bool, context: OperationContext,
    ) -> Result[None]: ...

    def subscribe(self, callback: Callable[[DisplayEvent], None]) -> Subscription: ...


class SessionStore(Protocol):
    async def save(self, snapshot: SessionSnapshot) -> Result[None]: ...

    async def load_all(self) -> tuple[SessionSnapshot, ...]: ...


class ReceiverStore(Protocol):
    async def get(self, receiver_id: ReceiverId) -> Result[SavedReceiver | None]: ...

    async def all(self) -> Result[tuple[SavedReceiver, ...]]: ...

    async def put(self, saved: SavedReceiver) -> Result[None]: ...

    async def remove_metadata(self, receiver_id: ReceiverId) -> Result[None]: ...


class OwnershipStore(Protocol):
    async def write(self, record: OwnershipRecord) -> Result[None]: ...

    async def all(self) -> Result[tuple[OwnershipRecord, ...]]: ...

    async def delete(self, owner_uuid: OwnerId) -> Result[None]: ...


class DaemonStore(Protocol):
    async def write(self, record: DaemonRecord) -> Result[None]: ...

    async def all(self) -> Result[tuple[DaemonRecord, ...]]: ...

    async def delete(self, instance_uuid: InstanceId) -> Result[None]: ...


class LaunchReceiptStore(Protocol):
    async def write(self, record: LaunchReceipt) -> Result[None]: ...

    async def all(self) -> Result[tuple[LaunchReceipt, ...]]: ...


class DaemonCleanupIntentStore(Protocol):
    async def write(self, record: DaemonCleanupIntent) -> Result[None]: ...

    async def all(self) -> Result[tuple[DaemonCleanupIntent, ...]]: ...


class SupervisorReleaseIntentStore(Protocol):
    async def write(self, record: SupervisorReleaseIntent) -> Result[None]: ...

    async def read(self) -> Result[SupervisorReleaseIntent | None]: ...


class ActivitySink(Protocol):
    def emit(self, event: ActivityEvent) -> None: ...


_REDACTED_ARGUMENT = "<redacted>"


def _validate_secret_indices(argv: tuple[str, ...], indices: tuple[int, ...]) -> None:
    """Refuse malformed secret metadata with a fixed, argv-free message."""
    if type(indices) is not tuple:
        raise ValueError("invalid secret indices")
    seen: set[int] = set()
    for index in indices:
        if type(index) is not int or not 0 <= index < len(argv) or index in seen:
            raise ValueError("invalid secret indices")
        seen.add(index)


@dataclass(frozen=True, kw_only=True, repr=False)
class CommandSpec:
    """Process launch data; declared secret indices are redacted for observation only.

    ``argv`` is the actual execution vector. A caller that must carry a credential
    declares its exact position in ``secret_indices``; observations use
    ``redacted_argv``, and no observation, journal or record keeps the raw vector.
    """

    argv: tuple[str, ...]
    env: Mapping[str, str]
    cwd: str | None = None
    pass_fds: tuple[int, ...] = ()
    secret_indices: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(self, "env", MappingProxyType(dict(self.env)))
        _validate_secret_indices(self.argv, self.secret_indices)

    @property
    def redacted_argv(self) -> tuple[str, ...]:
        """The observation projection; the execution vector is never rewritten."""
        positions = set(self.secret_indices)
        return tuple(
            _REDACTED_ARGUMENT if position in positions else argument
            for position, argument in enumerate(self.argv)
        )

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}(argv={self.redacted_argv!r}, env={dict(self.env)!r}, "
            f"cwd={self.cwd!r}, pass_fds={self.pass_fds!r}, "
            f"secret_indices={self.secret_indices!r})"
        )


@dataclass(frozen=True, kw_only=True)
class CommandOutput:
    exit_code: int
    stdout: bytes
    stderr: bytes


@dataclass(frozen=True, kw_only=True)
class CredentialProcessNotSpawned:
    diagnostic: Diagnostic


@dataclass(frozen=True, kw_only=True)
class CredentialProcessCompleted:
    """Completed child output, which must remain transient at process boundaries."""

    output: CommandOutput = field(repr=False, compare=False)

    def __repr__(self) -> str:
        return f"{type(self).__name__}(output=<transient>)"

    def __getstate__(self) -> object:
        raise TypeError("credential process output cannot be serialized")

    def __reduce__(self) -> object:
        raise TypeError("credential process output cannot be serialized")

    def __reduce_ex__(self, protocol: int) -> object:
        raise TypeError("credential process output cannot be serialized")


@dataclass(frozen=True, kw_only=True)
class CredentialProcessUncertain:
    reason: NoReplyReason

    def __post_init__(self) -> None:
        if type(self.reason) is not str or self.reason not in {
            "command_timeout", "service_shutdown", "child_cleanup_uncertain",
            "incomplete_reply", "malformed_reply", "dispatch_cancelled",
        }:
            raise ValueError("invalid credential process uncertainty reason")


CredentialProcessResult: TypeAlias = (
    CredentialProcessNotSpawned | CredentialProcessCompleted | CredentialProcessUncertain
)


@dataclass(frozen=True, kw_only=True)
class ProcessExit:
    identity: ProcessIdentity
    exit_code: int


class ProcessPort(Protocol):
    async def run(
        self, spec: CommandSpec, timeout: float, stdin: bytes | None = None,
    ) -> Result[CommandOutput]: ...

    async def run_credential(
        self,
        spec: CommandSpec,
        timeout: float,
        dispatch_fence: Callable[[], Result[None]],
    ) -> CredentialProcessResult: ...

    async def spawn(self, spec: CommandSpec) -> Result[ProcessIdentity]: ...

    def identity(self, pid: int) -> ProcessIdentity | None: ...

    def owned(self, identity: ProcessIdentity, owner_uuid: UUID, runtime_directory: str) -> bool: ...

    async def terminate(
        self, identity: ProcessIdentity, owner_uuid: UUID,
        runtime_directory: str, deadline: float, *, strict: bool = False,
        evidence: TerminationEvidence | None = None,
        revalidate: Callable[[], Result[TerminationEvidence]] | None = None,
    ) -> Result[None]: ...

    def subscribe(self, callback: Callable[[ProcessExit], None]) -> Subscription: ...


class AudioProbe(Protocol):
    async def check(self) -> Result[None]: ...


class ManagerPort(Protocol):
    async def dispatch(self, command: Command) -> CommandReceipt: ...

    def ingest(self, event: ResourceEvent) -> None: ...

    def snapshot(self, receiver_id: ReceiverId) -> SessionSnapshot: ...

    def subscribe(self, callback: Callable[[SessionSnapshot], None]) -> Subscription: ...

    async def shutdown(self) -> Result[None]: ...
