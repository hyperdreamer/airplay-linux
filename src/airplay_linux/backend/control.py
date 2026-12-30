"""Typed control adapter for the published doubletake CLI contract."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Literal, Protocol, TypeAlias, runtime_checkable
from uuid import UUID

from airplay_linux.backend.contract import (
    AckReply,
    BackendDevice,
    BackendFeatures,
    BackendReply,
    BackendStream,
    CredentialDispatchFailure,
    CredentialSubmissionReply,
    DevicesReply,
    DisconnectReply,
    StatusReply,
    decode_devices,
    decode_disconnect,
    decode_status,
    reject_duplicates,
)
from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.identity import ReceiverTarget
from airplay_linux.domain.operations import (
    InstanceId,
    OperationContext,
    ProcessIdentity,
    SensitiveText,
)
from airplay_linux.domain.ports import (
    CommandOutput,
    CommandSpec,
    Clock,
    CredentialProcessCompleted,
    CredentialProcessNotSpawned,
    CredentialProcessUncertain,
    Subscription,
    _REDACTED_ARGUMENT,
    _validate_secret_indices,
)
from airplay_linux.domain.relay import relay_credential_representable
from airplay_linux.domain.resources import (
    AudioPolicy,
    CaptureSource,
    Diagnostic,
    Err,
    ErrorCode,
    MirrorVideoPolicy,
    Ok,
    Result,
    Size,
    VolumeLevel,
    NoReplyReason,
)


if TYPE_CHECKING:
    from airplay_linux.domain.records import DaemonRecord


_ATTEMPT_ID_RE: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _validate_attempt_id(value: str | None, *, name: str = "attempt_id") -> None:
    if value is None:
        return
    if type(value) is not str:
        raise TypeError(f"{name} must be a string or None")
    if _ATTEMPT_ID_RE.fullmatch(value) is None:
        raise ValueError(f"{name} has invalid format")


def _validate_max_resolution(value: Size | None, *, name: str = "max_resolution") -> None:
    try:
        MirrorVideoPolicy(max_size=value)
        if value is not None:
            # Recheck the dimensions of an existing, potentially forged Size.
            Size(width=value.width, height=value.height)
    except (TypeError, ValueError) as error:
        if type(value) is not Size and value is not None:
            raise TypeError(f"{name} must be a Size or None") from error
        raise ValueError(f"{name} must have even integer dimensions between 2 and 16384") from error


def _validate_connect_resolution(max_resolution: Size | None, attempt_id: str | None) -> None:
    _validate_max_resolution(max_resolution)
    _validate_attempt_id(attempt_id)
    if (max_resolution is None) != (attempt_id is None):
        raise ValueError("connect max_resolution and attempt_id must be provided together")


def _validate_credential_resolution(max_resolution: Size | None, attempt_id: str | None) -> None:
    _validate_max_resolution(max_resolution)
    _validate_attempt_id(attempt_id)
    if max_resolution is not None and attempt_id is None:
        raise ValueError("credential max_resolution requires attempt_id")


def _validate_disconnect_resolution(attempt_id: str | None, resolution_failure_ack: bool) -> None:
    _validate_attempt_id(attempt_id)
    if type(resolution_failure_ack) is not bool:
        raise TypeError("resolution_failure_ack must be a boolean")
    if resolution_failure_ack and attempt_id is None:
        raise ValueError("resolution_failure_ack requires attempt_id")


class BackendOperation(StrEnum):
    status = "status"
    discover = "discover"
    devices = "devices"
    connect = "connect"
    disconnect = "disconnect"
    mute = "mute"
    unmute = "unmute"
    volume = "volume"
    audio_off = "audio_off"
    query_modes = "query_modes"
    start_audio = "start_audio"
    restart_audio = "restart_audio"
    begin_pairing = "begin_pairing"
    submit_pairing = "submit_pairing"
    cancel_pairing = "cancel_pairing"
    prepare_pairing = "prepare_pairing"
    commit_pairing = "commit_pairing"
    mark_invalid = "mark_invalid"
    revoke_pairing = "revoke_pairing"
    shutdown = "shutdown"

    STATUS = status
    DISCOVER = discover
    DEVICES = devices
    CONNECT = connect
    DISCONNECT = disconnect
    MUTE = mute
    UNMUTE = unmute
    VOLUME = volume
    AUDIO_OFF = audio_off
    QUERY_MODES = query_modes
    START_AUDIO = start_audio
    RESTART_AUDIO = restart_audio
    BEGIN_PAIRING = begin_pairing
    SUBMIT_PAIRING = submit_pairing
    CANCEL_PAIRING = cancel_pairing
    PREPARE_PAIRING = prepare_pairing
    COMMIT_PAIRING = commit_pairing
    MARK_INVALID = mark_invalid
    REVOKE_PAIRING = revoke_pairing
    SHUTDOWN = shutdown


@dataclass(frozen=True, kw_only=True)
class EmptyPayload:
    kind: str = "empty"


@dataclass(frozen=True, kw_only=True, repr=False)
class ConnectPayload:
    """Connect intent; credentials are never represented by ``repr``."""

    source: CaptureSource | None = None
    credential: SensitiveText | str | None = field(default=None, repr=False)
    audio: AudioPolicy | None = None
    initial_volume: VolumeLevel | None = None
    max_resolution: Size | None = None
    attempt_id: str | None = None

    def __post_init__(self) -> None:
        _validate_connect_resolution(self.max_resolution, self.attempt_id)
        if self.audio is not None and (
            type(self.audio) is not AudioPolicy or type(self.audio.enabled) is not bool
        ):
            raise TypeError("connect audio must be an AudioPolicy or None")
        if self.initial_volume is not None and type(self.initial_volume) is not VolumeLevel:
            raise TypeError("connect volume must be a VolumeLevel or None")

    def __repr__(self) -> str:
        source = "<present>" if self.source is not None else "None"
        credential = "<redacted>" if self.credential is not None else "None"
        return f"ConnectPayload(source={source}, credential={credential})"


@dataclass(frozen=True, kw_only=True)
class DisconnectPayload:
    """Optional attempt correlation for a target-bound disconnect."""

    attempt_id: str | None = None
    resolution_failure_ack: bool = False

    def __post_init__(self) -> None:
        _validate_disconnect_resolution(self.attempt_id, self.resolution_failure_ack)


@dataclass(frozen=True, repr=False)
class ProfileCommand:
    """One profile's execution argv plus the exact positions to redact.

    ``argv`` is what the runner executes.  Only a credential-bearing relay
    submission declares an index; every other command carries an empty tuple.
    Invalid metadata fails construction with one fixed, argv-free message.
    """

    argv: tuple[str, ...]
    secret_indices: tuple[int, ...] = ()

    def __post_init__(self) -> None:
        if type(self.argv) is not tuple or not all(type(arg) is str for arg in self.argv):
            raise ValueError("invalid profile command argv")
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
            f"ProfileCommand(argv={self.redacted_argv!r}, "
            f"secret_indices={self.secret_indices!r})"
        )


@dataclass(frozen=True, kw_only=True, repr=False)
class CredentialPayload:
    """Transient relay input plus the original start's proved option snapshot.

    Neither the value nor a stringified payload is ever printable.
    """

    value: SensitiveText | str
    audio: AudioPolicy | None = None
    initial_volume: VolumeLevel | None = None
    max_resolution: Size | None = None
    attempt_id: str | None = None

    def __post_init__(self) -> None:
        _validate_credential_resolution(self.max_resolution, self.attempt_id)

    def __repr__(self) -> str:
        return "CredentialPayload(value=<redacted>)"


@dataclass(frozen=True, kw_only=True)
class MutePayload:
    muted: bool


@dataclass(frozen=True, kw_only=True)
class VolumePayload:
    level: VolumeLevel

    def __post_init__(self) -> None:
        if type(self.level) is not VolumeLevel:
            raise TypeError("volume payload requires a VolumeLevel")


@dataclass(frozen=True, kw_only=True)
class AudioGatePayload:
    enabled: Literal[False] = False

    def __post_init__(self) -> None:
        if self.enabled is not False:
            raise TypeError("audio gate only accepts False")


@dataclass(frozen=True, kw_only=True, repr=False)
class SourcePayload:
    source: CaptureSource

    def __repr__(self) -> str:
        return "SourcePayload(source=<redacted>)"


@dataclass(frozen=True, kw_only=True, repr=False)
class PairingPayload:
    credential: SensitiveText | str

    def __repr__(self) -> str:
        return "PairingPayload(credential=<redacted>)"


@dataclass(frozen=True, kw_only=True)
class ModesPayload:
    pass


BackendPayload: TypeAlias = (
    EmptyPayload
    | ConnectPayload
    | DisconnectPayload
    | CredentialPayload
    | MutePayload
    | VolumePayload
    | AudioGatePayload
    | SourcePayload
    | PairingPayload
    | ModesPayload
)

# A caller-owned predicate the adapter re-evaluates at the dispatch boundary:
# after every adapter-owned await and immediately before the mutating child is
# spawned.  It returns the typed failure to report when the exact target or the
# cleanup ownership is no longer valid.
DispatchFence: TypeAlias = Callable[[], Result[None]]

# Operations that address a receiver target and change its state.  These are the
# commands whose dispatch must be fenced: a target can be replaced at the same
# address while an adapter-owned await is in flight, so the check has to happen
# at the spawn boundary rather than at entry.  Pairing/keyring operations are
# fenced by the trust coordinator's own generation fences and are not listed.
FENCE_REQUIRED_OPERATIONS: Final[frozenset[BackendOperation]] = frozenset(
    {
        BackendOperation.connect,
        BackendOperation.disconnect,
        BackendOperation.mute,
        BackendOperation.unmute,
        BackendOperation.volume,
        BackendOperation.audio_off,
        BackendOperation.start_audio,
        BackendOperation.restart_audio,
    }
)


def requires_dispatch_fence(operation: BackendOperation) -> bool:
    """True when this operation must be fenced at the dispatch boundary."""

    return operation in FENCE_REQUIRED_OPERATIONS


class BackendNoticeKind(StrEnum):
    status = "status"
    stream = "stream"
    pairing = "pairing"
    failed = "failed"


@dataclass(frozen=True, kw_only=True)
class BackendNotice:
    """Safe subscription event with a closed set of typed payload fields."""

    kind: BackendNoticeKind
    status: StatusReply | None = None
    target: str | None = None
    credential_kind: str | None = None
    diagnostic: Diagnostic | None = None


@dataclass(frozen=True, kw_only=True, repr=False)
class Handshake:
    """Runtime ownership proof; the owner token is never printable."""

    instance_uuid: InstanceId
    owner_token: SensitiveText | str
    daemon: ProcessIdentity
    protocol_version: str

    def __repr__(self) -> str:
        return (
            "Handshake("
            f"instance_uuid={self.instance_uuid!r}, owner_token=<redacted>, "
            f"daemon={self.daemon!r}, protocol_version={self.protocol_version!r})"
        )


@dataclass(frozen=True, kw_only=True)
class OwnershipProof:
    """Transient proof; no identifying or legacy secret-bearing value is printed."""

    kind: Literal["handshake", "evidence"]
    daemon: ProcessIdentity = field(repr=False)
    socket_entry: tuple[int, int] = field(repr=False)
    generation: int = field(repr=False)
    handshake: Handshake | None = field(repr=False)

    def __post_init__(self) -> None:
        if self.kind not in {"handshake", "evidence"}:
            raise ValueError("invalid ownership proof kind")
        if (self.kind == "handshake") != isinstance(self.handshake, Handshake):
            raise ValueError("invalid ownership proof handshake")
        if self.kind == "evidence" and self.handshake is not None:
            raise ValueError("invalid ownership proof handshake")


@runtime_checkable
class OwnershipAuthority(Protocol):
    """Dormant authorization seam; production composition selects it at activation."""

    def allows(self, operation: BackendOperation) -> bool: ...

    async def prove(self, record: DaemonRecord) -> Result[OwnershipProof]: ...

    async def authorize(
        self, record: DaemonRecord, operation: BackendOperation,
        target: ReceiverTarget | None, fence: DispatchFence | None,
    ) -> Result[OwnershipProof]: ...

    async def confirm(
        self, record: DaemonRecord, proof: OwnershipProof,
    ) -> Result[None]: ...

    async def release(self, record: DaemonRecord) -> Result[None]: ...


@dataclass(frozen=True, kw_only=True)
class _Subscription:
    _close_action: Callable[[], None] = field(repr=False, compare=False)
    _closed: bool = field(default=False, init=False, repr=False, compare=False)

    def close(self) -> None:
        if self._closed:
            return
        object.__setattr__(self, "_closed", True)
        self._close_action()


class CredentialRelayControl(Protocol):
    async def submit_credential(
        self,
        target: ReceiverTarget,
        payload: CredentialPayload,
        context: OperationContext,
        *,
        dispatch_fence: DispatchFence,
    ) -> CredentialSubmissionReply | CredentialDispatchFailure: ...


@runtime_checkable
class BackendControl(Protocol):
    async def request(
        self,
        operation: BackendOperation,
        target: ReceiverTarget | None,
        payload: BackendPayload,
        context: OperationContext | None,
        *,
        dispatch_fence: DispatchFence | None = None,
        ownership_proof: OwnershipProof | None = None,
    ) -> Result[BackendReply]: ...

    def subscribe(self, callback: Callable[[BackendNotice], None]) -> Subscription: ...

    async def handshake(
        self, owner_token: SensitiveText | str, instance_uuid: InstanceId,
    ) -> Result[Handshake | OwnershipProof]: ...

    async def close(self) -> None: ...


def _diag(code: ErrorCode, *, command: str | None = None) -> Diagnostic:
    return diagnostic(code, command=command)


def _err(code: ErrorCode, *, command: str | None = None) -> Err:
    return Err(error=_diag(code, command=command))


def _resolution_payload_error(payload: BackendPayload) -> Err | None:
    try:
        if isinstance(payload, ConnectPayload):
            _validate_connect_resolution(payload.max_resolution, payload.attempt_id)
        elif isinstance(payload, CredentialPayload):
            _validate_credential_resolution(payload.max_resolution, payload.attempt_id)
        elif isinstance(payload, DisconnectPayload):
            _validate_disconnect_resolution(payload.attempt_id, payload.resolution_failure_ack)
    except (TypeError, ValueError):
        return _err(ErrorCode.invalid_input)
    return None


def _has_resolution_options(payload: BackendPayload) -> bool:
    if isinstance(payload, (ConnectPayload, CredentialPayload)):
        return payload.max_resolution is not None or payload.attempt_id is not None
    if isinstance(payload, DisconnectPayload):
        return payload.attempt_id is not None or payload.resolution_failure_ack is True
    return False


def _default_features() -> BackendFeatures:
    # These are the capabilities usable through the documented v0.5 CLI.  The
    # application-owned lifecycle and trust/source gates remain deliberately off.
    return BackendFeatures(
        profile="doubletake-0.5",
        version="0.5.0",
        foreground_control=False,
        owner_handshake=False,
        multi_target=True,
        target_bound_pairing=False,
        physical_source=False,
        virtual_source=False,
        audio_probe=True,
        audio_restart=False,
        target_mute=True,
        keyring=False,
        provisional_commit=False,
        cancel_pairing=False,
        revoke_pairing=False,
        query_modes=False,
    )


def _application_contract_features() -> BackendFeatures:
    """Capabilities of the deterministic, non-live adapter contract fixture."""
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


@dataclass(frozen=True, kw_only=True, repr=False)
class PublishedDoubletakeProfile:
    """The externally documented v0.5 command mapping.

    ``socket_path`` has no default on purpose: every command is bound to an
    explicitly selected private socket rather than the daemon's ambient default.
    """

    socket_path: str
    name: str = "doubletake-0.5"
    version: str = "0.5.0"
    provenance: str = "published-release"
    live_support_proven: bool = False
    features: BackendFeatures = field(default_factory=_default_features)
    owner_token: SensitiveText | str | None = field(default=None, repr=False)
    instance_uuid: InstanceId | None = None
    protocol_version: str | None = None

    def __repr__(self) -> str:
        return (
            "PublishedDoubletakeProfile("
            f"socket_path={self.socket_path!r}, name={self.name!r}, "
            f"version={self.version!r}, provenance={self.provenance!r}, "
            f"live_support_proven={self.live_support_proven!r}, "
            f"features={self.features!r})"
        )

    def _operation(self, operation: BackendOperation | str) -> BackendOperation | None:
        try:
            return operation if isinstance(operation, BackendOperation) else BackendOperation(operation)
        except (TypeError, ValueError):
            return None

    def try_argv(
        self,
        operation: BackendOperation | str,
        target: ReceiverTarget | None,
        payload: BackendPayload,
    ) -> Result[ProfileCommand]:
        op = self._operation(operation)
        if op is None:
            return _err(ErrorCode.unsupported_operation)
        if type(self.socket_path) is not str or not self.socket_path or not self.socket_path.startswith("/") or "\x00" in self.socket_path:
            return _err(ErrorCode.stale_socket)
        if not isinstance(payload, (EmptyPayload, ConnectPayload, DisconnectPayload, CredentialPayload, MutePayload, VolumePayload, AudioGatePayload, SourcePayload, PairingPayload, ModesPayload)):
            return _err(ErrorCode.invalid_input)
        resolution_error = _resolution_payload_error(payload)
        if resolution_error is not None:
            return resolution_error
        if _has_resolution_options(payload) and not self.features.target_resolution:
            return _err(ErrorCode.unsupported_operation)

        target_text: str | None = None
        if target is not None:
            if not isinstance(target, ReceiverTarget) or type(target.canonical_host) is not str:
                return _err(ErrorCode.invalid_input)
            if not target.canonical_host or any(char.isspace() for char in target.canonical_host):
                return _err(ErrorCode.invalid_input)
            target_text = target.canonical_host

        if op in {BackendOperation.status, BackendOperation.discover, BackendOperation.devices}:
            if target is not None:
                return _err(ErrorCode.invalid_input)
            command = op.value
            return Ok(value=ProfileCommand(argv=(
                "doubletake-ctl", "-socket", self.socket_path, command,
            )))

        if op in {BackendOperation.disconnect, BackendOperation.mute, BackendOperation.unmute}:
            if target_text is None:
                return _err(ErrorCode.unsupported_operation)
            if op in {BackendOperation.mute, BackendOperation.unmute} and not isinstance(payload, (EmptyPayload, MutePayload)):
                return _err(ErrorCode.invalid_input)
            if op is BackendOperation.disconnect:
                if not isinstance(payload, (EmptyPayload, DisconnectPayload)):
                    return _err(ErrorCode.invalid_input)
                arguments = (op.value, target_text)
                if isinstance(payload, DisconnectPayload) and payload.attempt_id is not None:
                    arguments += ("--attempt-id", payload.attempt_id)
                if isinstance(payload, DisconnectPayload) and payload.resolution_failure_ack:
                    arguments += ("--resolution-failure-ack",)
                return Ok(value=ProfileCommand(argv=(
                    "doubletake-ctl", "-socket", self.socket_path, *arguments,
                )))
            return Ok(value=ProfileCommand(argv=(
                "doubletake-ctl", "-socket", self.socket_path, op.value, target_text,
            )))

        if op in {BackendOperation.volume, BackendOperation.audio_off}:
            if target_text is None or not self.features.target_volume:
                return _err(ErrorCode.unsupported_operation)
            if op is BackendOperation.volume:
                if type(payload) is not VolumePayload or type(payload.level) is not VolumeLevel:
                    return _err(ErrorCode.invalid_input)
                arguments = ("volume", str(payload.level.value), target_text)
            else:
                if type(payload) is not AudioGatePayload or payload.enabled is not False:
                    return _err(ErrorCode.invalid_input)
                arguments = ("audio", "off", target_text)
            return Ok(value=ProfileCommand(argv=(
                "doubletake-ctl", "-socket", self.socket_path, *arguments,
            )))

        if op is BackendOperation.connect:
            if target_text is None:
                return _err(ErrorCode.unsupported_operation)
            if not isinstance(payload, (EmptyPayload, ConnectPayload)):
                return _err(ErrorCode.invalid_input)
            if isinstance(payload, ConnectPayload):
                # The published CLI places PIN/password arguments in argv.  The
                # adapter must never put caller secrets into a process command.
                if payload.credential is not None:
                    return _err(ErrorCode.unsupported_operation)
                if payload.source is not None:
                    return _err(ErrorCode.unsupported_source)
                if payload.audio is not None or payload.initial_volume is not None:
                    if not self.features.target_volume:
                        return _err(ErrorCode.unsupported_operation)
                    if (
                        (payload.audio is not None and (
                            type(payload.audio) is not AudioPolicy or type(payload.audio.enabled) is not bool
                        ))
                        or (payload.initial_volume is not None and type(payload.initial_volume) is not VolumeLevel)
                        or (payload.initial_volume is not None and payload.audio is not None and not payload.audio.enabled)
                    ):
                        return _err(ErrorCode.invalid_input)
                arguments = ()
                if payload.audio is not None:
                    arguments += ("--audio", "on" if payload.audio.enabled else "off")
                if payload.initial_volume is not None:
                    arguments += ("--volume", str(payload.initial_volume.value))
                if payload.max_resolution is not None:
                    arguments += ("--max-resolution", f"{payload.max_resolution.width}x{payload.max_resolution.height}")
                if payload.attempt_id is not None:
                    arguments += ("--attempt-id", payload.attempt_id)
                return Ok(value=ProfileCommand(argv=(
                    "doubletake-ctl", "-socket", self.socket_path, "connect",
                    target_text, *arguments,
                )))
            return Ok(value=ProfileCommand(argv=(
                "doubletake-ctl", "-socket", self.socket_path, "connect", target_text,
            )))

        if op is BackendOperation.submit_pairing:
            # The one public credential-bearing mapping: a target-bound connect
            # whose final token is the receiver tool's own credential.  The
            # targetless ``pin`` form is never emitted.
            if target_text is None or not self.features.credential_relay:
                return _err(ErrorCode.unsupported_operation)
            if type(payload) is not CredentialPayload:
                return _err(ErrorCode.invalid_input)
            if payload.audio is not None or payload.initial_volume is not None:
                if not self.features.target_volume:
                    return _err(ErrorCode.unsupported_operation)
            if (
                (payload.audio is not None and (
                    type(payload.audio) is not AudioPolicy
                    or type(payload.audio.enabled) is not bool
                ))
                or (
                    payload.initial_volume is not None
                    and type(payload.initial_volume) is not VolumeLevel
                )
                or (
                    payload.initial_volume is not None
                    and payload.audio is not None
                    and not payload.audio.enabled
                )
            ):
                return _err(ErrorCode.invalid_input)
            credential = _secret_text(payload.value)
            if not _relay_value_representable(credential):
                return _err(ErrorCode.invalid_input)
            arguments = () if payload.audio is None else (
                "--audio", "on" if payload.audio.enabled else "off",
            )
            if payload.initial_volume is not None:
                arguments += ("--volume", str(payload.initial_volume.value))
            if payload.max_resolution is not None:
                arguments += (
                    "--max-resolution",
                    f"{payload.max_resolution.width}x{payload.max_resolution.height}",
                )
            if payload.attempt_id is not None:
                arguments += ("--attempt-id", payload.attempt_id)
            completed = (
                "doubletake-ctl", "-socket", self.socket_path, "connect",
                target_text, *arguments, credential,
            )
            return Ok(value=ProfileCommand(
                argv=completed, secret_indices=(len(completed) - 1,),
            ))

        # No other operation has a published v0.5 command mapping.
        return _err(ErrorCode.unsupported_operation)

    def argv(
        self,
        operation: BackendOperation | str,
        target: ReceiverTarget | None,
        payload: BackendPayload,
    ) -> ProfileCommand:
        result = self.try_argv(operation, target, payload)
        if isinstance(result, Err):
            raise ValueError(result.error.code.value)
        return result.value


@dataclass(frozen=True, kw_only=True, repr=False)
class ApplicationContractProfile(PublishedDoubletakeProfile):
    """Explicit v1 application fixture profile; never an installed backend claim.

    Its argv is a deterministic test transport name, not a doubletake command.
    Keeping this profile separate from :class:`PublishedDoubletakeProfile` makes
    it impossible for help probing to silently advertise the application schema.
    """

    name: str = "application-contract-v1"
    version: str = "v1"
    provenance: str = "application-contract-fixture"
    live_support_proven: bool = False
    features: BackendFeatures = field(default_factory=_application_contract_features)
    protocol_version: str | None = "v1"

    def __post_init__(self) -> None:
        if self.provenance != "application-contract-fixture":
            raise ValueError("application contract provenance is fixed")
        if self.live_support_proven:
            raise ValueError("application contract cannot claim live support")
        if self.protocol_version != "v1":
            raise ValueError("application contract protocol must be v1")
        if self.features.profile != "application-contract-v1":
            raise ValueError("application contract feature profile mismatch")

    def try_argv(
        self,
        operation: BackendOperation | str,
        target: ReceiverTarget | None,
        payload: BackendPayload,
    ) -> Result[ProfileCommand]:
        op = self._operation(operation)
        if op is None:
            return _err(ErrorCode.unsupported_operation)
        if (
            type(self.socket_path) is not str
            or not self.socket_path
            or not self.socket_path.startswith("/")
            or "\x00" in self.socket_path
        ):
            return _err(ErrorCode.stale_socket)
        if not isinstance(
            payload,
            (EmptyPayload, ConnectPayload, DisconnectPayload, CredentialPayload, MutePayload,
             VolumePayload, AudioGatePayload, SourcePayload, PairingPayload, ModesPayload),
        ):
            return _err(ErrorCode.invalid_input)
        resolution_error = _resolution_payload_error(payload)
        if resolution_error is not None:
            return resolution_error
        if _has_resolution_options(payload) and not self.features.target_resolution:
            return _err(ErrorCode.unsupported_operation)
        target_text: str | None = None
        if target is not None:
            if not isinstance(target, ReceiverTarget) or type(target.canonical_host) is not str:
                return _err(ErrorCode.invalid_input)
            if not target.canonical_host or any(char.isspace() for char in target.canonical_host):
                return _err(ErrorCode.invalid_input)
            target_text = target.canonical_host
        reads = {BackendOperation.status, BackendOperation.discover, BackendOperation.devices}
        target_operations = set(BackendOperation) - reads - {BackendOperation.shutdown}
        if op in reads or op is BackendOperation.shutdown:
            if target is not None:
                return _err(ErrorCode.invalid_input)
        elif op in target_operations and target_text is None:
            return _err(ErrorCode.unsupported_operation)
        if op in {BackendOperation.volume, BackendOperation.audio_off}:
            checked = super().try_argv(op, target, payload)
            if isinstance(checked, Err):
                return checked
        if op is BackendOperation.connect and isinstance(payload, ConnectPayload):
            if payload.audio is not None or payload.initial_volume is not None:
                checked = super().try_argv(op, target, payload)
                if isinstance(checked, Err):
                    return checked
        # Payload values, including credentials, are consumed by the fake
        # socket/process harness and are intentionally never placed in argv.
        argv = ("application-contract-v1", "-socket", self.socket_path, op.value)
        return Ok(value=ProfileCommand(
            argv=argv + ((target_text,) if target_text is not None else ()),
        ))


class UnsupportedControl:
    """Fail-closed implementation used when no compatible backend is proven."""

    def __init__(self, *, code: ErrorCode = ErrorCode.unsupported_operation) -> None:
        self._code = code
        self._closed = False

    async def request(
        self,
        operation: BackendOperation,
        target: ReceiverTarget | None,
        payload: BackendPayload,
        context: OperationContext | None,
        *,
        dispatch_fence: DispatchFence | None = None,
        ownership_proof: OwnershipProof | None = None,
    ) -> Result[BackendReply]:
        return _err(self._code)

    def subscribe(self, callback: Callable[[BackendNotice], None]) -> Subscription:
        return _Subscription(_close_action=lambda: None)

    async def handshake(
        self, owner_token: SensitiveText | str, instance_uuid: InstanceId,
    ) -> Result[Handshake]:
        return _err(ErrorCode.dependency_incompatible)

    async def close(self) -> None:
        self._closed = True


class PublishedDoubletakeControl:
    """Process-port adapter for the read-only and target-scoped CLI surface."""

    def __init__(
        self,
        process,
        profile: PublishedDoubletakeProfile,
        *,
        timeout: float = 5.0,
        clock: Clock | None = None,
        record: DaemonRecord | None = None,
        authority: OwnershipAuthority | None = None,
    ) -> None:
        self._process = process
        self._profile = profile
        self._timeout = timeout
        self._clock = clock
        self._closed = False
        self._callbacks: list[Callable[[BackendNotice], None]] = []
        self._handshake: Handshake | None = None
        self._ownership_proof: OwnershipProof | None = None
        self._record = record
        self._authority = authority

    def subscribe(self, callback: Callable[[BackendNotice], None]) -> Subscription:
        self._callbacks.append(callback)

        def remove() -> None:
            if callback in self._callbacks:
                self._callbacks.remove(callback)

        return _Subscription(_close_action=remove)

    def _emit(self, notice: BackendNotice) -> None:
        for callback in tuple(self._callbacks):
            try:
                callback(notice)
            except Exception:
                # A subscriber cannot be allowed to turn a backend result into
                # an untyped or secret-bearing failure.
                continue

    def _public_authority(self) -> bool:
        return self._record is not None and self._authority is not None

    def _available(self, operation: BackendOperation) -> bool:
        features = self._profile.features
        if (features.profile in {"doubletake-0.5", "doubletake-0.5+source"}
                and features.owned_daemon_control and not self._public_authority()):
            return False
        if operation in {BackendOperation.status, BackendOperation.discover, BackendOperation.devices}:
            return True
        if operation in {BackendOperation.volume, BackendOperation.audio_off}:
            if not features.target_volume or not features.multi_target:
                return False
            if self._public_authority() and not features.owned_daemon_control:
                return False
        if features.profile in {"doubletake-0.5", "doubletake-0.5+source"}:
            return self._public_authority() and self._authority.allows(operation)
        if self._public_authority():
            return self._authority.allows(operation)
        if not features.owner_handshake:
            return False
        if operation is BackendOperation.disconnect:
            return features.multi_target
        if operation in {BackendOperation.mute, BackendOperation.unmute}:
            return features.multi_target and features.target_mute
        if operation in {BackendOperation.volume, BackendOperation.audio_off}:
            return features.multi_target and features.target_volume
        if operation is BackendOperation.connect:
            return all(
                (
                    features.foreground_control,
                    features.owner_handshake,
                    features.multi_target,
                    features.target_bound_pairing,
                    features.physical_source or features.virtual_source,
                    features.provisional_commit,
                    features.cancel_pairing,
                    features.revoke_pairing,
                )
            )
        if operation is BackendOperation.query_modes:
            return features.query_modes
        if operation is BackendOperation.shutdown:
            return features.owner_handshake
        if operation in {BackendOperation.start_audio, BackendOperation.restart_audio}:
            return features.audio_restart
        if operation is BackendOperation.begin_pairing:
            return features.target_bound_pairing and features.cancel_pairing
        if operation is BackendOperation.submit_pairing:
            return features.target_bound_pairing and features.keyring and features.provisional_commit
        if operation is BackendOperation.prepare_pairing:
            return features.target_bound_pairing and features.keyring and features.provisional_commit
        if operation is BackendOperation.commit_pairing:
            return features.keyring and features.provisional_commit
        if operation is BackendOperation.mark_invalid:
            return features.revoke_pairing
        if operation is BackendOperation.cancel_pairing:
            return features.cancel_pairing
        if operation is BackendOperation.revoke_pairing:
            return features.revoke_pairing
        return False

    def _normalize_operation(self, operation: BackendOperation | str) -> BackendOperation | None:
        try:
            return operation if isinstance(operation, BackendOperation) else BackendOperation(operation)
        except (TypeError, ValueError):
            return None

    def _relay_submission(self, operation: BackendOperation) -> bool:
        """Whether this profile/operation is the proved public relay submission.

        Derived from the actual operation and the recognized public profile with
        proved ``credential_relay``; never from a caller flag or the payload.
        """
        features = self._profile.features
        return (
            operation is BackendOperation.submit_pairing
            and features.profile in {"doubletake-0.5", "doubletake-0.5+source"}
            and features.credential_relay
        )

    def _command_refusal(
        self, command: ProfileCommand, operation: BackendOperation,
    ) -> Err | None:
        """Validate redaction metadata before any I/O, at the adapter boundary."""
        if type(operation) is not BackendOperation or not isinstance(command, ProfileCommand):
            return _err(ErrorCode.invalid_input)
        try:
            _validate_secret_indices(command.argv, command.secret_indices)
        except ValueError:
            return _err(ErrorCode.invalid_input)
        if operation is BackendOperation.submit_pairing:
            # A proved public relay command must declare exactly its final
            # credential token; the application-contract fixture keeps the
            # transactional empty tuple.  Every other operation carries none.
            if self._relay_submission(operation):
                if command.secret_indices != (len(command.argv) - 1,):
                    return _err(ErrorCode.invalid_input)
        elif command.secret_indices:
            return _err(ErrorCode.invalid_input)
        return None

    async def submit_credential(
        self,
        target: ReceiverTarget,
        payload: CredentialPayload,
        context: OperationContext,
        *,
        dispatch_fence: DispatchFence,
    ) -> CredentialSubmissionReply | CredentialDispatchFailure:
        """Dispatch the target-bound relay command through the credential runner."""
        operation = BackendOperation.submit_pairing
        if dispatch_fence is None:
            return _credential_no_spawn(ErrorCode.dependency_incompatible)
        if self._closed:
            return _credential_no_spawn(ErrorCode.daemon_failed)
        if not isinstance(target, ReceiverTarget) or not isinstance(payload, CredentialPayload):
            return _credential_no_spawn(ErrorCode.invalid_input)
        command = self._profile.try_argv(operation, target, payload)
        if isinstance(command, Err):
            return _credential_no_spawn(command.error.code)
        refusal = self._command_refusal(command.value, operation)
        if refusal is not None:
            return _credential_no_spawn(refusal.error.code)
        if not self._available(operation) or not self._public_authority():
            return _credential_no_spawn(ErrorCode.dependency_incompatible)
        try:
            ownership = await self._revalidate_ownership(
                operation, target, dispatch_fence,
            )
        except asyncio.CancelledError:
            return _credential_no_spawn(ErrorCode.stale_event)
        except Exception:
            return _credential_no_spawn(ErrorCode.ownership_mismatch)
        if isinstance(ownership, Err):
            return _credential_no_spawn(ownership.error.code)
        proof = ownership.value
        fenced = self._evaluate_dispatch_fence(dispatch_fence)
        if isinstance(fenced, Err):
            return _credential_no_spawn(fenced.error.code)
        try:
            process_result = await self._process.run_credential(
                CommandSpec(
                    argv=command.value.argv,
                    env={},
                    secret_indices=command.value.secret_indices,
                ),
                timeout=self._timeout,
                dispatch_fence=dispatch_fence,
            )
        except asyncio.CancelledError:
            return _credential_uncertain("dispatch_cancelled")
        except Exception:
            return _credential_uncertain("child_cleanup_uncertain")
        if isinstance(process_result, CredentialProcessNotSpawned):
            return _credential_no_spawn(process_result.diagnostic.code)
        if isinstance(process_result, CredentialProcessUncertain):
            return _credential_uncertain(process_result.reason)
        if not isinstance(process_result, CredentialProcessCompleted):
            return _credential_uncertain("malformed_reply")
        output = process_result.output
        if not isinstance(output, CommandOutput):
            return _credential_uncertain("malformed_reply")
        if output.exit_code not in {0, 1}:
            return _credential_uncertain("incomplete_reply")
        try:
            response = self._response_object(output)
        except Exception:
            return _credential_uncertain("malformed_reply")
        if not isinstance(response, dict):
            return _credential_uncertain("malformed_reply")
        fixed_negative = _fixed_negative_diagnostic(
            response, output.exit_code, BackendOperation.submit_pairing,
            target, payload, credential=True,
        )
        if fixed_negative is _FIXED_NEGATIVE_MALFORMED:
            return _credential_uncertain("malformed_reply")
        if type(response.get("ok")) is not bool:
            return _credential_uncertain("malformed_reply")
        reply_at = self._now()
        accepted = response["ok"]
        try:
            confirmation = await self._authority.confirm(self._record, proof)
        except asyncio.CancelledError:
            confirmation = _err(ErrorCode.stale_event)
        except Exception:
            confirmation = _err(ErrorCode.ownership_mismatch)
        if not isinstance(confirmation, Ok):
            failure = confirmation if isinstance(confirmation, Err) else _err(ErrorCode.ownership_mismatch)
            return CredentialDispatchFailure(
                error=failure.error,
                dispatch_state="acknowledged",
                refusal="stale",
                reply_at=reply_at,
                reply_accepted=accepted,
            )
        if accepted:
            return CredentialSubmissionReply(reply_at=reply_at, accepted=True)
        if isinstance(fixed_negative, Diagnostic):
            return CredentialDispatchFailure(
                error=fixed_negative,
                dispatch_state="acknowledged",
                refusal="rejected",
                reply_at=reply_at,
                reply_accepted=False,
            )
        return CredentialDispatchFailure(
            error=_diag(ErrorCode.receiver_rejected),
            dispatch_state="acknowledged",
            refusal="rejected",
            reply_at=reply_at,
            reply_accepted=False,
        )

    def _now(self) -> float:
        try:
            if self._clock is not None:
                value = self._clock.now()
                if type(value) is float:
                    return value
        except Exception:
            pass
        return asyncio.get_running_loop().time()

    async def _run(
        self, command: ProfileCommand, *, operation: BackendOperation,
    ) -> Result[CommandOutput]:
        refused = self._command_refusal(command, operation)
        if refused is not None:
            return refused
        executable = command.argv[0] if command.argv else None
        try:
            value = await asyncio.wait_for(
                self._process.run(
                    CommandSpec(
                        argv=command.argv, env={},
                        secret_indices=command.secret_indices,
                    ),
                    timeout=self._timeout,
                    stdin=None,
                ),
                timeout=self._timeout,
            )
        except asyncio.TimeoutError:
            return _err(ErrorCode.daemon_failed)
        except FileNotFoundError:
            return _err(ErrorCode.dependency_missing, command=executable)
        except OSError:
            return _err(ErrorCode.dependency_missing, command=executable)
        except Exception:
            return _err(ErrorCode.dependency_incompatible)
        if isinstance(value, Err):
            code = getattr(value.error, "code", ErrorCode.dependency_incompatible)
            if code is ErrorCode.dependency_missing:
                return _err(ErrorCode.dependency_missing, command=executable)
            if code in {ErrorCode.cleanup_timeout, ErrorCode.daemon_failed, ErrorCode.transport_failed}:
                return _err(ErrorCode.daemon_failed)
            return _err(ErrorCode.dependency_incompatible)
        if not isinstance(value, Ok) or not isinstance(value.value, CommandOutput):
            return _err(ErrorCode.dependency_incompatible)
        # doubletake-ctl serializes a valid {"ok": false, ...} response and
        # exits 1 for a receiver-level rejection.  Preserve the output for the
        # typed decoder; launch/transport failures have already returned above.
        if type(value.value.exit_code) is not int:
            return _err(ErrorCode.dependency_incompatible)
        return value

    def _ownership_check(self, status: StatusReply) -> Result[None]:
        if self._public_authority():
            # Public status omits the legacy owner token, daemon identity,
            # instance UUID, protocol and socket fields. Receipt-backed evidence
            # supplies the binding; supplied legacy metadata is not authority.
            if any(
                value is not None for value in (
                    status.owner_token, status.instance_uuid, status.daemon,
                    status.socket_path, status.protocol_version,
                )
            ):
                return _err(ErrorCode.ownership_mismatch)
            return Ok(value=None)
        expected_owner = self._profile.owner_token
        expected_instance = self._profile.instance_uuid
        if expected_owner is not None:
            actual_owner = status.owner_token
            if actual_owner is None:
                return _err(ErrorCode.ownership_mismatch)
            expected_text = _secret_text(expected_owner)
            if expected_text is None or actual_owner != expected_text:
                return _err(ErrorCode.ownership_mismatch)
        if expected_instance is not None:
            if status.instance_uuid is None or status.instance_uuid != expected_instance:
                return _err(ErrorCode.ownership_mismatch)
        if status.socket_path is not None and status.socket_path != self._profile.socket_path:
            return _err(ErrorCode.stale_socket)
        if self._profile.protocol_version is not None:
            if status.protocol_version != self._profile.protocol_version:
                return _err(ErrorCode.dependency_incompatible)
        return Ok(value=None)

    @staticmethod
    def _evaluate_dispatch_fence(fence: DispatchFence) -> Result[None]:
        try:
            checked = fence()
        except Exception:
            return _err(ErrorCode.dependency_incompatible)
        if isinstance(checked, Err):
            return checked
        if isinstance(checked, Ok) and checked.value is None:
            return checked
        return _err(ErrorCode.dependency_incompatible)

    @staticmethod
    def _response_object(output: CommandOutput) -> object:
        try:
            raw = output.stdout.decode("utf-8")
            return json.loads(raw, object_pairs_hook=reject_duplicates)
        except (AttributeError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            return None

    @staticmethod
    def _is_mutation(operation: BackendOperation) -> bool:
        return operation not in {
            BackendOperation.status,
            BackendOperation.discover,
            BackendOperation.devices,
        }

    async def _public_prove(self) -> Result[OwnershipProof]:
        if not self._public_authority():
            return _err(ErrorCode.dependency_incompatible)
        result = await self._authority.prove(self._record)
        if isinstance(result, Err):
            return result
        if not isinstance(result.value, OwnershipProof) or result.value.kind != "evidence":
            return _err(ErrorCode.ownership_mismatch)
        return result

    async def _revalidate_ownership(
        self, operation: BackendOperation, target: ReceiverTarget | None,
        fence: DispatchFence | None,
    ) -> Result[OwnershipProof | None]:
        """Recheck the exact authenticated daemon before each mutation."""
        if self._public_authority():
            authorized = await self._authority.authorize(
                self._record, operation, target, fence,
            )
            if isinstance(authorized, Err):
                return authorized
            proof = authorized.value
            if not isinstance(proof, OwnershipProof) or proof.kind != "evidence":
                return _err(ErrorCode.ownership_mismatch)
            current = await self._authority.prove(self._record)
            if isinstance(current, Err):
                return current
            if current.value != proof:
                return _err(ErrorCode.stale_event)
            return Ok(value=proof)
        handshake = self._handshake
        if handshake is None:
            return _err(ErrorCode.dependency_incompatible)
        argv_result = self._profile.try_argv(
            BackendOperation.status, None, EmptyPayload(),
        )
        if isinstance(argv_result, Err):
            return argv_result
        process_result = await self._run(
            argv_result.value, operation=BackendOperation.status,
        )
        if isinstance(process_result, Err):
            return process_result
        output = process_result.value
        response = self._response_object(output)
        if not isinstance(response, dict):
            return _err(
                ErrorCode.daemon_failed
                if output.exit_code != 0
                else ErrorCode.dependency_incompatible
            )
        if response.get("ok") is not True:
            return _err(ErrorCode.ownership_mismatch)
        if output.exit_code != 0:
            return _err(ErrorCode.daemon_failed)
        status = decode_status(response)
        if isinstance(status, Err):
            return status
        ownership = self._ownership_check(status)
        if isinstance(ownership, Err):
            self._handshake = None
            return ownership
        expected_owner = _secret_text(handshake.owner_token)
        if (
            status.socket_path != self._profile.socket_path
            or status.instance_uuid != handshake.instance_uuid
            or status.owner_token != expected_owner
            or status.daemon != handshake.daemon
            or status.protocol_version != handshake.protocol_version
        ):
            self._handshake = None
            if status.socket_path != self._profile.socket_path:
                return _err(ErrorCode.stale_socket)
            return _err(ErrorCode.ownership_mismatch)
        return Ok(value=None)

    async def request(
        self,
        operation: BackendOperation | str,
        target: ReceiverTarget | None,
        payload: BackendPayload,
        context: OperationContext | None,
        *,
        dispatch_fence: DispatchFence | None = None,
        ownership_proof: OwnershipProof | None = None,
    ) -> Result[BackendReply]:
        """Dispatch one typed command against an already admitted target.

        ``dispatch_fence`` is the caller's exact-target (or cleanup-ownership)
        freshness predicate. For connect, disconnect, mute, unmute, start_audio
        and restart_audio this adapter **requires** it: with no fence supplied the
        call returns a typed failure *before any I/O at all*, so a wrapper that
        accepts the keyword and drops it cannot even run the ownership probe. Mutating
        commands evaluate the supplied fence after this adapter's own awaited
        ownership revalidation and before spawning, so a mismatch is detected at
        the dispatch boundary rather than after the reply. Read-only commands never
        consult it.

        Trust boundary: the fence is trusted, not authenticated. This adapter
        cannot tell whether the callable it was given is the caller's genuine
        target check, and it cannot defend against same-process code that
        substitutes a permissive predicate, changes the target, or bypasses this
        method. Callers must forward the original predicate and the unchanged
        target; see the composition note on ``DoubleTakeTransport``.
        """
        if self._closed:
            return _err(ErrorCode.daemon_failed)
        op = self._normalize_operation(operation)
        if op is None:
            return _err(ErrorCode.unsupported_operation)
        argv_result = self._profile.try_argv(op, target, payload)
        if isinstance(argv_result, Err):
            return argv_result
        if not self._available(op):
            return _err(ErrorCode.dependency_incompatible)

        read_proof: OwnershipProof | None = None
        ownership: OwnershipProof | None = None
        if not self._is_mutation(op) and self._public_authority():
            proved = await self._public_prove()
            if isinstance(proved, Err):
                return proved
            read_proof = proved.value
            if ownership_proof is not None and ownership_proof != read_proof:
                return _err(ErrorCode.stale_event)

        if self._is_mutation(op):
            # A required fence that is absent rejects before any I/O at all: an
            # unfenced target-addressed state change must not even run the
            # ownership probe, let alone spawn the mutation. This is the guard
            # that holds when a wrapper accepts ``dispatch_fence`` and drops it,
            # because the wrapper reaches this method with ``None``.
            if requires_dispatch_fence(op) and dispatch_fence is None:
                return _err(ErrorCode.dependency_incompatible)
            ownership_result = await self._revalidate_ownership(op, target, dispatch_fence)
            if isinstance(ownership_result, Err):
                return ownership_result
            ownership = ownership_result.value
            if ownership_proof is not None and ownership != ownership_proof:
                return _err(ErrorCode.stale_event)
            # Closing the dispatch window: no await may separate this
            # re-evaluation from the spawn below, so a replacement admitted
            # during the ownership query can never receive this command. Pairing
            # and keyring mutations may supply a fence too; honour it either way.
            if dispatch_fence is not None:
                fenced = dispatch_fence()
                if isinstance(fenced, Err):
                    return fenced

        process_result = await self._run(argv_result.value, operation=op)
        if self._public_authority():
            proof = ownership if self._is_mutation(op) else read_proof
            if proof is None:
                return _err(ErrorCode.ownership_mismatch)
            confirmed = await self._authority.confirm(self._record, proof)
            if isinstance(confirmed, Err):
                return confirmed
        if isinstance(process_result, Err):
            return process_result
        output = process_result.value
        response = self._response_object(output)
        if not isinstance(response, dict):
            if (
                response is not None
                and op is BackendOperation.disconnect
                and isinstance(payload, DisconnectPayload)
                and payload.attempt_id is not None
            ):
                return _err(ErrorCode.dependency_incompatible)
            return _err(
                ErrorCode.daemon_failed
                if output.exit_code != 0
                else ErrorCode.dependency_incompatible
            )
        fixed_negative = _fixed_negative_diagnostic(
            response, output.exit_code, op, target, payload,
        )
        if fixed_negative is _FIXED_NEGATIVE_MALFORMED:
            return _err(ErrorCode.dependency_incompatible)
        if isinstance(fixed_negative, Diagnostic):
            return Err(error=fixed_negative)
        if type(response.get("ok")) is not bool:
            if (
                op is BackendOperation.disconnect
                and isinstance(payload, DisconnectPayload)
                and payload.attempt_id is not None
            ):
                return _err(ErrorCode.dependency_incompatible)
            return _err(
                ErrorCode.daemon_failed
                if output.exit_code != 0
                else ErrorCode.dependency_incompatible
            )
        if (
            op is BackendOperation.disconnect
            and isinstance(payload, DisconnectPayload)
            and payload.attempt_id is not None
        ):
            if target is None:
                return _err(ErrorCode.dependency_incompatible)
            expected_exit = 0 if response["ok"] else 1
            if output.exit_code != expected_exit:
                return _err(ErrorCode.dependency_incompatible)
            parsed = decode_disconnect(
                response, target=target.canonical_host, attempt_id=payload.attempt_id,
            )
            if isinstance(parsed, Err):
                return parsed
            if parsed.outcome == "attempt_mismatch":
                return _err(ErrorCode.cleanup_timeout)
            self._emit(BackendNotice(kind=BackendNoticeKind.stream, target=parsed.target))
            return Ok(value=parsed)
        if response["ok"] is False:
            # The published CLI uses exit 1 for this valid rejection envelope.
            # Keep rejection fixed and operation-specific; never copy its free
            # form ``error`` field into a diagnostic.
            if output.exit_code not in {0, 1} or (
                op in {BackendOperation.volume, BackendOperation.audio_off} and output.exit_code != 1
            ):
                return _err(ErrorCode.daemon_failed)
            return _err(_rejection_code(op))
        if output.exit_code != 0:
            return _err(ErrorCode.daemon_failed)

        if op is BackendOperation.status:
            decoded = decode_status(response)
            if isinstance(decoded, Err):
                return decoded
            ownership = self._ownership_check(decoded)
            if isinstance(ownership, Err):
                return ownership
            self._emit(BackendNotice(kind=BackendNoticeKind.status, status=decoded))
            return Ok(value=decoded)
        if op in {BackendOperation.discover, BackendOperation.devices}:
            decoded = decode_devices(response)
            if isinstance(decoded, Err):
                return decoded
            return Ok(value=decoded)

        if op in {BackendOperation.volume, BackendOperation.audio_off}:
            decoded = decode_status(response)
            if isinstance(decoded, Err):
                return _err(ErrorCode.audio_volume_failed)
            checked = self._ownership_check(decoded)
            if isinstance(checked, Err):
                return checked
            matches = [stream for stream in decoded.streams if stream.target == target.canonical_host]
            if len(matches) != 1:
                return _err(ErrorCode.audio_volume_failed)
            stream = matches[0]
            if op is BackendOperation.volume:
                if not (
                    stream.state == "streaming" and stream.has_audio
                    and stream.volume_state == "applied" and stream.audio_closed is False
                    and stream.volume == payload.level.value
                ):
                    return _err(ErrorCode.audio_volume_failed)
            elif stream.audio_closed is not True:
                return _err(ErrorCode.audio_volume_failed)
            self._emit(BackendNotice(kind=BackendNoticeKind.stream, status=decoded))
            return Ok(value=decoded)

        if op in {BackendOperation.mute, BackendOperation.unmute}:
            parsed = _parse_mute_ack(response, op, target)
        elif op is BackendOperation.disconnect:
            parsed = _parse_disconnect_ack(response, target, payload)
        else:
            parsed = _parse_ack(response, op, target)
        if isinstance(parsed, Err):
            return parsed
        if isinstance(parsed, DisconnectReply) and parsed.outcome == "attempt_mismatch":
            return _err(ErrorCode.cleanup_timeout)
        self._emit(BackendNotice(kind=BackendNoticeKind.stream, target=parsed.target))
        return Ok(value=parsed)

    async def handshake(
        self, owner_token: SensitiveText | str, instance_uuid: InstanceId,
    ) -> Result[Handshake | OwnershipProof]:
        if self._closed:
            return _err(ErrorCode.daemon_failed)
        if self._public_authority():
            proof = await self._public_prove()
            if isinstance(proof, Err):
                return proof
            self._ownership_proof = proof.value
            return proof
        if not self._profile.features.owner_handshake:
            return _err(ErrorCode.dependency_incompatible)
        if _secret_text(owner_token) is None or not isinstance(instance_uuid, UUID):
            return _err(ErrorCode.invalid_input)
        expected_owner = _secret_text(owner_token)
        if expected_owner is None:
            return _err(ErrorCode.invalid_input)
        configured_owner = _secret_text(self._profile.owner_token)
        if configured_owner is not None and configured_owner != expected_owner:
            return _err(ErrorCode.ownership_mismatch)
        if self._profile.instance_uuid is not None and self._profile.instance_uuid != instance_uuid:
            return _err(ErrorCode.ownership_mismatch)
        result = await self.request(BackendOperation.status, None, EmptyPayload(), None)
        if isinstance(result, Err):
            return result
        status = result.value
        if (
            status.owner_token != expected_owner
            or status.instance_uuid != instance_uuid
            or status.socket_path != self._profile.socket_path
            or status.daemon is None
            or not status.protocol_version
        ):
            return _err(
                ErrorCode.stale_socket
                if status.socket_path != self._profile.socket_path
                else ErrorCode.ownership_mismatch
            )
        if (
            self._profile.protocol_version is not None
            and status.protocol_version != self._profile.protocol_version
        ):
            return _err(ErrorCode.dependency_incompatible)
        handshake = Handshake(
            instance_uuid=instance_uuid,
            owner_token=owner_token,
            daemon=status.daemon,
            protocol_version=status.protocol_version,
        )
        self._handshake = handshake
        return Ok(value=handshake)

    async def close(self) -> None:
        self._closed = True
        self._handshake = None
        self._ownership_proof = None
        self._callbacks.clear()


class HandshakeAuthority:
    """Retain the fixture's equality checks through nonrecursive raw status I/O.

    Entry/generation observations and the complete lifecycle release operation
    are injected. Merely constructing this authority never changes the public
    adapter's selection or admission gates.
    """

    def __init__(
        self, control: PublishedDoubletakeControl, *,
        socket_entry: Callable[[DaemonRecord], Result[tuple[int, int]]],
        generation: Callable[[DaemonRecord], int],
        release: Callable[[DaemonRecord], Awaitable[Result[None]]] | None = None,
    ) -> None:
        self._control = control
        self._socket_entry = socket_entry
        self._generation = generation
        self._release = release

    def allows(self, operation: BackendOperation) -> bool:
        return (
            isinstance(operation, BackendOperation)
            and self._control._profile.features.owner_handshake
            and self._control._available(operation)
        )

    async def prove(self, record: DaemonRecord) -> Result[OwnershipProof]:
        control, profile = self._control, self._control._profile
        if control._closed or not profile.features.owner_handshake:
            return _err(ErrorCode.dependency_incompatible)
        if record.socket_path != profile.socket_path:
            return _err(ErrorCode.stale_socket)
        if (
            record.daemon is None
            or (profile.instance_uuid is not None and profile.instance_uuid != record.instance_uuid)
            or (profile.owner_token is not None and _secret_text(profile.owner_token) != record.owner_token)
            or (profile.protocol_version is not None and profile.protocol_version != record.protocol_version)
        ):
            return _err(ErrorCode.ownership_mismatch)
        try:
            entry_before = self._socket_entry(record)
            generation_before = self._generation(record)
        except Exception:
            return _err(ErrorCode.ownership_mismatch)
        if isinstance(entry_before, Err):
            return entry_before
        argv = profile.try_argv(BackendOperation.status, None, EmptyPayload())
        if isinstance(argv, Err):
            return argv
        response = await control._run(argv.value, operation=BackendOperation.status)
        if isinstance(response, Err):
            return response
        if response.value.exit_code != 0:
            return _err(ErrorCode.daemon_failed)
        status = decode_status(control._response_object(response.value))
        if isinstance(status, Err):
            return status
        checked = control._ownership_check(status)
        if isinstance(checked, Err):
            return checked
        if status.socket_path != record.socket_path:
            return _err(ErrorCode.stale_socket)
        if (
            status.owner_token != record.owner_token
            or status.instance_uuid != record.instance_uuid
            or status.daemon != record.daemon
            or status.protocol_version != record.protocol_version
        ):
            return _err(ErrorCode.ownership_mismatch)
        try:
            entry_after = self._socket_entry(record)
            generation_after = self._generation(record)
        except Exception:
            return _err(ErrorCode.ownership_mismatch)
        if isinstance(entry_after, Err):
            return entry_after
        if entry_before != entry_after or generation_before != generation_after:
            return _err(ErrorCode.stale_event)
        if (
            not isinstance(entry_after, Ok)
            or type(entry_after.value) is not tuple or len(entry_after.value) != 2
            or type(entry_after.value[0]) is not int or entry_after.value[0] < 0
            or type(entry_after.value[1]) is not int or entry_after.value[1] <= 0
            or type(generation_after) is not int or generation_after <= 0
        ):
            return _err(ErrorCode.ownership_mismatch)
        return Ok(value=OwnershipProof(
            kind="handshake", daemon=record.daemon, socket_entry=entry_after.value,
            generation=generation_after, handshake=Handshake(
                instance_uuid=record.instance_uuid, owner_token=record.owner_token,
                daemon=record.daemon, protocol_version=record.protocol_version,
            ),
        ))

    async def authorize(
        self, record: DaemonRecord, operation: BackendOperation,
        target: ReceiverTarget | None, fence: DispatchFence | None,
    ) -> Result[OwnershipProof]:
        if operation is BackendOperation.shutdown or not self.allows(operation):
            return _err(ErrorCode.dependency_incompatible)
        if requires_dispatch_fence(operation) and (target is None or fence is None):
            return _err(ErrorCode.dependency_incompatible)
        proof = await self.prove(record)
        if isinstance(proof, Err):
            return proof
        if fence is not None and PublishedDoubletakeControl._is_mutation(operation):
            checked = fence()
            if isinstance(checked, Err):
                return checked
            if not isinstance(checked, Ok) or checked.value is not None:
                return _err(ErrorCode.dependency_incompatible)
        return proof

    async def confirm(
        self, record: DaemonRecord, proof: OwnershipProof,
    ) -> Result[None]:
        if not isinstance(proof, OwnershipProof) or proof.kind != "handshake":
            return _err(ErrorCode.ownership_mismatch)
        current = await self.prove(record)
        if isinstance(current, Err):
            return current
        if current.value != proof:
            return _err(ErrorCode.stale_event)
        return Ok(value=None)

    async def release(self, record: DaemonRecord) -> Result[None]:
        if self._release is None or not self.allows(BackendOperation.shutdown):
            return _err(ErrorCode.dependency_incompatible)
        proof = await self.prove(record)
        if isinstance(proof, Err):
            return proof
        return await self._release(record)


def _relay_value_representable(value: str | None) -> bool:
    if type(value) is not str or not value or "\0" in value:
        return False
    if not relay_credential_representable(value):
        return False
    try:
        os.fsencode(value)
    except (UnicodeEncodeError, ValueError):
        return False
    return True


def _credential_no_spawn(code: ErrorCode) -> CredentialDispatchFailure:
    return CredentialDispatchFailure(
        error=_diag(code), dispatch_state="no_spawn",
    )


def _credential_uncertain(reason: NoReplyReason) -> CredentialDispatchFailure:
    return CredentialDispatchFailure(
        error=_diag(ErrorCode.cleanup_timeout),
        dispatch_state="uncertain",
        reason=reason,
    )


def _secret_text(value: SensitiveText | str | None) -> str | None:
    if isinstance(value, SensitiveText):
        try:
            return value.reveal_for_backend()
        except Exception:
            return None
    if type(value) is str:
        return value
    return None


def _rejection_code(operation: BackendOperation) -> ErrorCode:
    if operation in {BackendOperation.volume, BackendOperation.audio_off}:
        return ErrorCode.audio_volume_failed
    if operation in {BackendOperation.mute, BackendOperation.unmute}:
        return ErrorCode.audio_mute_failed
    if operation in {BackendOperation.start_audio, BackendOperation.restart_audio}:
        return ErrorCode.audio_unavailable
    return ErrorCode.receiver_rejected


_FIXED_NEGATIVE_MALFORMED = object()
_FIXED_INVALID_INPUT_ERRORS = frozenset({
    "invalid_input", "stale_start_options", "attempt_reused",
})


def _fixed_negative_diagnostic(
    value: dict[str, object], exit_code: int, operation: BackendOperation,
    target: ReceiverTarget | None, payload: BackendPayload, *, credential: bool = False,
) -> Diagnostic | object | None:
    code = value.get("code")
    error = value.get("error")
    if "code" not in value:
        if type(error) is str and (
            error in _FIXED_INVALID_INPUT_ERRORS or error == "cleanup_timeout"
        ):
            return _FIXED_NEGATIVE_MALFORMED
        return None
    if (
        type(code) is not str or type(error) is not str
        or value.get("ok") is not False or exit_code != 1
        or "disconnect_outcome" in value or "outcome" in value
    ):
        return _FIXED_NEGATIVE_MALFORMED

    expected_attempt = getattr(payload, "attempt_id", None)
    identity_fields = {name for name in ("target", "attempt_id") if name in value}
    if identity_fields:
        if identity_fields != {"target", "attempt_id"}:
            return _FIXED_NEGATIVE_MALFORMED
        expected_target = target.canonical_host if target is not None else None
        if type(value["target"]) is not str or value["target"] != expected_target:
            return _FIXED_NEGATIVE_MALFORMED
        if (
            type(value["attempt_id"]) is not str
            or expected_attempt is None
            or value["attempt_id"] != expected_attempt
        ):
            return _FIXED_NEGATIVE_MALFORMED

    if code == "invalid_input":
        if operation not in {
            BackendOperation.connect, BackendOperation.disconnect,
            BackendOperation.submit_pairing,
        }:
            return _FIXED_NEGATIVE_MALFORMED
        if error not in _FIXED_INVALID_INPUT_ERRORS:
            return _FIXED_NEGATIVE_MALFORMED
        return replace(_diag(ErrorCode.invalid_input), detail=error)

    if code != "cleanup_timeout" or error != "cleanup_timeout":
        return _FIXED_NEGATIVE_MALFORMED
    if "disconnect_outcome" in value:
        return _FIXED_NEGATIVE_MALFORMED
    if credential:
        return replace(_diag(ErrorCode.cleanup_timeout), detail=error)
    if operation is not BackendOperation.disconnect or not isinstance(payload, DisconnectPayload):
        return _FIXED_NEGATIVE_MALFORMED
    if target is None or payload.attempt_id is None or identity_fields != {"target", "attempt_id"}:
        return _FIXED_NEGATIVE_MALFORMED
    return replace(_diag(ErrorCode.cleanup_timeout), detail=error)


def _parse_disconnect_ack(
    value: object,
    target: ReceiverTarget | None,
    payload: BackendPayload,
) -> AckReply | DisconnectReply | Err:
    if not isinstance(payload, DisconnectPayload) or payload.attempt_id is None:
        if type(value) is not dict or type(value.get("ok")) is not bool:
            return _err(ErrorCode.dependency_incompatible)
        if value["ok"] is not True:
            return _err(ErrorCode.receiver_rejected)
        state = value.get("state")
        if state is not None and (type(state) is not str or not state):
            return _err(ErrorCode.dependency_incompatible)
        return AckReply(
            operation=BackendOperation.disconnect.value,
            state=state,
            target=target.canonical_host if target is not None else None,
        )
    if target is None or type(value) is not dict:
        return _err(ErrorCode.dependency_incompatible)
    return decode_disconnect(
        value, target=target.canonical_host, attempt_id=payload.attempt_id,
    )


def _parse_ack(
    value: object,
    operation: BackendOperation,
    target: ReceiverTarget | None,
) -> AckReply | Err:
    if type(value) is not dict or type(value.get("ok")) is not bool:
        return _err(ErrorCode.dependency_incompatible)
    if value["ok"] is not True:
        return _err(ErrorCode.receiver_rejected)
    state = value.get("state")
    if state is not None and (type(state) is not str or not state):
        return _err(ErrorCode.dependency_incompatible)
    muted = value.get("audio_muted")
    if muted is not None and type(muted) is not bool:
        return _err(ErrorCode.dependency_incompatible)
    return AckReply(
        operation=operation.value,
        state=state,
        target=target.canonical_host if target is not None else None,
        muted=muted,
    )


def _parse_mute_ack(
    value: object,
    operation: BackendOperation,
    target: ReceiverTarget | None,
) -> AckReply | Err:
    """Confirm mute from exactly one matching published stream entry."""
    if target is None:
        return _err(ErrorCode.audio_mute_failed)
    status = decode_status(value)
    if isinstance(status, Err):
        return _err(ErrorCode.audio_mute_failed)
    matches = [stream for stream in status.streams if stream.target == target.canonical_host]
    if len(matches) != 1:
        return _err(ErrorCode.audio_mute_failed)
    expected = operation is BackendOperation.mute
    if matches[0].audio_muted is not expected:
        return _err(ErrorCode.audio_mute_failed)
    return AckReply(
        operation=operation.value,
        state=status.state,
        target=target.canonical_host,
        muted=matches[0].audio_muted,
    )


__all__ = [
    "AckReply",
    "ApplicationContractProfile",
    "AudioGatePayload",
    "BackendControl",
    "BackendDevice",
    "BackendFeatures",
    "BackendNotice",
    "BackendNoticeKind",
    "BackendOperation",
    "BackendPayload",
    "BackendReply",
    "BackendStream",
    "ConnectPayload",
    "CredentialDispatchFailure",
    "CredentialRelayControl",
    "CredentialSubmissionReply",
    "CredentialPayload",
    "DevicesReply",
    "DisconnectPayload",
    "DispatchFence",
    "EmptyPayload",
    "Handshake",
    "HandshakeAuthority",
    "ModesPayload",
    "MutePayload",
    "OwnershipAuthority",
    "OwnershipProof",
    "PairingPayload",
    "ProfileCommand",
    "PublishedDoubletakeControl",
    "PublishedDoubletakeProfile",
    "SourcePayload",
    "StatusReply",
    "UnsupportedControl",
    "VolumePayload",
]
