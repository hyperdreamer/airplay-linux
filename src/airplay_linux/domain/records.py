"""Explicit disk records and public session snapshots, never generic projections."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal

from .identity import _validate_generation
from .relay import TerminationProof
from .resources import (
    AudioPolicy,
    AudioState,
    DisplayState,
    IntentStage,
    SessionPhase,
    TransportState,
    TrustState,
    _validate_mirror_size,
)

if TYPE_CHECKING:
    from uuid import UUID

    from .identity import ReceiverId, ReceiverTarget, ServiceRecord
    from .operations import (
        ChallengeView,
        DisplayHandle,
        InstanceId,
        LeaseId,
        OpaqueCredentialRef,
        OperationId,
        OwnerId,
        ProcessIdentity,
        StreamHandle,
    )
    from .relay import CredentialPromptState
    from .resources import (
        Diagnostic,
        ErrorCode,
        Mode,
        PhysicalMonitorSource,
        ResolutionDecision,
        Size,
        StartRequest,
    )


def _freeze_properties(
    values: Mapping[str, Mapping[str, str | int | bool]],
) -> Mapping[str, Mapping[str, str | int | bool]]:
    return MappingProxyType({key: MappingProxyType(dict(properties)) for key, properties in values.items()})


@dataclass(frozen=True, kw_only=True)
class LayoutSnapshot:
    outputs: Mapping[str, Mapping[str, str | int | bool]]
    baseline_hash: str
    observation_subject: str | None = field(default=None, compare=False, repr=False)
    observation_sequence: int | None = field(default=None, compare=False, repr=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "outputs", _freeze_properties(self.outputs))


@dataclass(frozen=True, kw_only=True)
class OwnershipRecord:
    schema_version: int
    owner_uuid: OwnerId
    app_instance_uuid: InstanceId
    runtime_directory: str
    creation_operation_id: OperationId
    receiver_id: ReceiverId
    endpoint_fingerprint: str
    desired_state: Literal["active", "removing"]
    stage: Literal["reserved", "helper_started", "output_observed", "published", "removing"]
    requested_size: Size
    observed_size: Size | None
    helper: ProcessIdentity | None
    connector: str | None
    output_id: str | None
    created_utc: str
    last_configuration_step: str
    baseline: LayoutSnapshot
    last_applied: Mapping[str, Mapping[str, str | int | bool]]
    provider_version: str
    capability_fingerprint: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "last_applied", _freeze_properties(self.last_applied))


@dataclass(frozen=True, kw_only=True)
class DaemonRecord:
    """Authentication data is confined to runtime storage and omitted from repr."""

    schema_version: int
    instance_uuid: InstanceId
    owner_token: str = field(repr=False)
    app: ProcessIdentity
    supervisor: ProcessIdentity | None
    daemon: ProcessIdentity | None
    protocol_version: str
    socket_path: str
    lifecycle: Literal["starting", "running", "stopping"]
    runtime_directory: str


@dataclass(frozen=True, kw_only=True)
class DaemonReservation:
    """Required immutable launch identity; observation and credentials are separate."""

    schema_version: int
    launch_uuid: UUID = field(repr=False)
    instance_uuid: InstanceId = field(repr=False)
    app: ProcessIdentity = field(repr=False)
    owner_uid: int = field(repr=False)
    boot_id: str = field(repr=False)
    runtime_directory: str = field(repr=False)
    runtime_device: int = field(repr=False)
    runtime_inode: int = field(repr=False)
    endpoint_generation: int
    socket_name: str = field(repr=False)
    protocol_version: str


@dataclass(frozen=True, kw_only=True)
class LaunchReceipt(DaemonReservation):
    """Append-only observed evidence across one launch's durable transitions."""

    state: Literal["reserved", "detached", "bound", "ready", "stopping", "stopped", "failed"]
    daemon_instance_uuid: InstanceId | None = field(repr=False)
    supervisor: ProcessIdentity | None = field(repr=False)
    daemon: ProcessIdentity | None = field(repr=False)
    entry_device: int | None = field(repr=False)
    entry_inode: int | None = field(repr=False)
    socket_inode: int | None = field(repr=False)
    peer_pid: int | None = field(repr=False)
    peer_start_ticks: int | None = field(repr=False)
    peer_uid: int | None = field(repr=False)
    status_state: str | None
    credential_service: Literal["keyring_proven", "file_refused", "unknown"]
    failure: ErrorCode | None
    updated_at: float
    recovery_attempt_id: OperationId | None = field(default=None, repr=False)


@dataclass(frozen=True, kw_only=True)
class DaemonCleanupIntent:
    launch_uuid: UUID = field(repr=False)
    reason: ErrorCode
    intent_at: float
    completed_at: float | None
    outcome: Literal["stopped"] | ErrorCode | None


@dataclass(frozen=True, kw_only=True)
class SupervisorReleaseIntent:
    schema_version: int
    launch_uuid: UUID = field(repr=False)
    instance_uuid: InstanceId = field(repr=False)
    app: ProcessIdentity = field(repr=False)
    supervisor: ProcessIdentity = field(repr=False)
    daemon: ProcessIdentity = field(repr=False)
    reason: Literal["application-exited", "parent-mismatch"]
    intent_at: float


@dataclass(frozen=True, kw_only=True)
class AuthorityOwner:
    schema: Literal["airplay-linux/daemon-authority-owner/v1"]
    instance_uuid: InstanceId = field(repr=False)
    app: ProcessIdentity = field(repr=False)
    boot_id: str = field(repr=False)
    acquired_at: float


@dataclass(frozen=True, kw_only=True)
class ProbeVerdict:
    schema: Literal["airplay-linux/credential-service-proof"]
    version: int
    service_leg: Literal["passed", "failed", "not_run"]
    backend_positive_leg: Literal["passed", "failed", "not_run"]
    backend_negative_leg: Literal["passed", "failed", "not_run"]
    failure: ErrorCode | None


@dataclass(frozen=True, kw_only=True)
class OriginalDaemonIdentity:
    launch_uuid: UUID = field(repr=False)
    instance_uuid: InstanceId = field(repr=False)
    endpoint_generation: int
    daemon_process: ProcessIdentity = field(repr=False)
    runtime_directory: str = field(repr=False)
    socket_path: str = field(repr=False)


@dataclass(frozen=True, kw_only=True)
class OwnedDaemonReadinessEvidence:
    launch_uuid: UUID = field(repr=False)
    recovery_attempt_id: OperationId = field(repr=False)
    instance_uuid: InstanceId = field(repr=False)
    endpoint_generation: int
    runtime_directory: str = field(repr=False)
    socket_path: str = field(repr=False)
    daemon_pid: int
    daemon_start_ticks: int
    socket_device: int
    socket_inode: int
    verified_at: float


@dataclass(frozen=True, kw_only=True)
class ReleaseAttemptTerminalEvidence:
    outcome: Literal["not_spawned", "replacement_terminated"]
    replacement_launch_uuid: UUID | None = field(repr=False)
    process_evidence: Literal["no_child", "pid_absent", "pidfd_exited"]
    verified_at: float


@dataclass(frozen=True, kw_only=True)
class ReleaseAttempt:
    attempt_id: OperationId = field(repr=False)
    replacement_runtime_directory: str = field(repr=False)
    replacement_socket_path: str = field(repr=False)
    status: Literal["intended", "ready", "terminal"]
    replacement_instance_uuid: InstanceId | None = field(repr=False)
    replacement_endpoint_generation: int | None
    readiness: OwnedDaemonReadinessEvidence | None
    terminal_evidence: ReleaseAttemptTerminalEvidence | None


@dataclass(frozen=True, kw_only=True)
class NoSpawnRetirement:
    failure: ErrorCode
    stop_cleanup_settled: bool
    observed_at: float


@dataclass(frozen=True, kw_only=True)
class TerminalReplyRetirement:
    reply_at: float
    accepted: bool
    target_observation: Literal["streaming", "absent", "not_streaming_at_deadline"]
    observation_at: float
    stop_cleanup_settled: bool


@dataclass(frozen=True, kw_only=True)
class ReleaseEvidence:
    old_daemon_termination: TerminationProof
    replacement_instance_uuid: InstanceId = field(repr=False)
    replacement_endpoint_generation: int
    replacement_runtime_directory: str = field(repr=False)
    replacement_socket_path: str = field(repr=False)
    readiness: OwnedDaemonReadinessEvidence


@dataclass(frozen=True, kw_only=True)
class MarkerRetirement:
    kind: Literal["no_spawn", "terminal_reply", "daemon_replaced"]
    no_spawn: NoSpawnRetirement | None
    reply: TerminalReplyRetirement | None
    release: ReleaseEvidence | None


@dataclass(frozen=True, kw_only=True)
class CredentialRecoveryMarker:
    schema_version: int
    target: str = field(repr=False)
    receiver_id: ReceiverId = field(repr=False)
    start_operation_id: OperationId = field(repr=False)
    original_daemon: OriginalDaemonIdentity
    marker_generation: int
    state: Literal["watching", "release_pending", "retired"]
    automatic_status_checks: bool
    release_attempt: ReleaseAttempt | None
    retirement: MarkerRetirement | None


@dataclass(frozen=True, kw_only=True)
class AudioStartReceipt:
    audio: bool
    volume_state: str | None = None
    level: int | None = None

    def __post_init__(self) -> None:
        if type(self.audio) is not bool:
            raise TypeError("receipt audio must be a boolean")
        _validate_volume_state(self.volume_state)
        _validate_optional_volume("receipt level", self.level, minimum=0)
        if self.volume_state == "applied" and self.level is None:
            raise ValueError("applied volume requires a level")


def _validate_volume_state(state: str | None) -> None:
    if state is None:
        return
    if type(state) is not str:
        raise TypeError("volume state must be a string or None")
    if state not in ("unrequested", "pending", "applied", "refused"):
        raise ValueError("invalid volume state")


def _validate_optional_volume(name: str, value: int | None, *, minimum: int) -> None:
    if value is None:
        return
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer or None")
    if not minimum <= value <= 100:
        raise ValueError(f"{name} must be between {minimum} and 100")


@dataclass(frozen=True, kw_only=True)
class SessionSnapshot:
    receiver_id: ReceiverId
    target: ReceiverTarget | None = None
    online: bool = False
    mode: Mode | None = None
    intent_active: bool = False
    intent_stage: IntentStage = IntentStage.idle
    phase: SessionPhase = SessionPhase.Offline
    transport: TransportState = TransportState.Idle
    display: DisplayState = DisplayState.None_
    audio: AudioState = AudioState.Disabled
    trust: TrustState = TrustState.Unknown
    physical_source: PhysicalMonitorSource | None = None
    display_handle: DisplayHandle | None = None
    ownership_uuid: OwnerId | None = None
    resolution: ResolutionDecision | None = None
    observed_resolution: Size | None = None
    mirror_video_size: Size | None = None
    accepted_resolution: Size | None = None
    audio_policy: AudioPolicy = AudioPolicy()
    muted: bool = False
    stream: StreamHandle | None = None
    challenge: ChallengeView | None = None
    last_error: Diagnostic | None = None
    reconnect_attempt: int = 0
    next_retry_at: float | None = None
    operation_id: OperationId | None = None
    session_generation: int = 0
    transport_lease_id: LeaseId | None = None
    trust_generation: int = 0
    audio_operation_id: OperationId | None = None
    queued_start: StartRequest | None = None
    cleanup_pending: bool = False
    remembered_volume: int | None = None
    effective_volume: int | None = None
    last_audible_volume: int | None = None
    volume_state: str | None = None
    audio_close_pending: bool = False
    volume_save_failed: bool = False
    credential_prompt: CredentialPromptState | None = None

    def __post_init__(self) -> None:
        _validate_generation("session_generation", self.session_generation)
        _validate_generation("trust_generation", self.trust_generation)
        _validate_generation("reconnect_attempt", self.reconnect_attempt)
        _validate_mirror_size("mirror video size", self.mirror_video_size)
        _validate_optional_volume("remembered volume", self.remembered_volume, minimum=1)
        _validate_optional_volume("effective volume", self.effective_volume, minimum=0)
        _validate_optional_volume("last audible volume", self.last_audible_volume, minimum=1)
        _validate_volume_state(self.volume_state)
        for name in ("audio_close_pending", "volume_save_failed"):
            if type(getattr(self, name)) is not bool:
                raise TypeError(f"{name} must be a boolean")

    @classmethod
    def idle(cls, receiver_id: ReceiverId, online: bool = False) -> SessionSnapshot:
        return cls(
            receiver_id=receiver_id,
            online=online,
            phase=SessionPhase.Available if online else SessionPhase.Offline,
        )


@dataclass(frozen=True, kw_only=True)
class SavedReceiver:
    """Non-secret preferences; stores must reject ambiguous receiver identities."""

    receiver_id: ReceiverId
    service_metadata: tuple[ServiceRecord, ...]
    display_name: str
    last_endpoint: ReceiverTarget | None
    continuity_fingerprint: str
    credential_ref: OpaqueCredentialRef | None
    remembered_resolution: ResolutionDecision | None
    remembered_volume: int | None = None

    def __post_init__(self) -> None:
        _validate_optional_volume("remembered volume", self.remembered_volume, minimum=1)


@dataclass(frozen=True, kw_only=True)
class RecoveryItem:
    kind: Literal["recovering", "removing", "orphan", "cleanup_required", "discarded"]
    record: OwnershipRecord
    handle: DisplayHandle | None
    diagnostic: Diagnostic | None


@dataclass(frozen=True, kw_only=True)
class ActivityEvent:
    """Only the diagnostics layer's allowlisted fields may reach an activity sink."""

    utc: str
    code: str
    receiver_id: ReceiverId | None
    message: str
    fields: Mapping[str, str | int | bool]

    def __post_init__(self) -> None:
        object.__setattr__(self, "fields", MappingProxyType(dict(self.fields)))
