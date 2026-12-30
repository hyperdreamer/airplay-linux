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
        "attempt_id=original_attempt_id",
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
        "video_size=replace(selected_row.video_size, width=selected_row.source.width, height=selected_row.source.height)",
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
        'or result.value.outcome not in {"active_stopped", "failure_acknowledged", "already_retired"}',
        'or result.value.outcome not in {"active_stopped", "failure_acknowledged", "already_retired"} or any(row.target == stream.target.canonical_host for row in (await self._read_status(stream.daemon, code=ErrorCode.cleanup_timeout)).value.streams)',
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
        "if _has_resolution_options(payload) and not self.features.target_resolution:",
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
        "key.codec == selectedCaptureKey.codec && (entry.maxResolution == nil || key == selectedCaptureKey)",
        "key.codec == selectedCaptureKey.codec",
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
        "if _, ok := d.resolutionCompleted[key]; ok && d.streams[request.Target] == nil {",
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
        "response := d.disconnectStateLocked(request, DisconnectAttemptMismatch, false)\n\t\td.mu.Unlock()\n\t\treturn response",
        "response := d.disconnectStateLocked(request, DisconnectAlreadyRetired, true)\n\t\td.mu.Unlock()\n\t\treturn response",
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
    "completion_evidence_evicted": ("go", "func (d *Daemon) handleAttemptDisconnect("),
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
    "completed_pair_checked_after_active_target": ("go", "func (d *Daemon) handleAttemptDisconnect("),
    "completion_evicted_when_new_attempt_starts": ("go", "func (d *Daemon) handleConnect("),
    "unknown_attempt_returns_retired": ("go", "func (d *Daemon) handleAttemptDisconnect("),
    "virtual_candidate_uses_mirror_telemetry": ("python", "Presenter._resolution_choices"),
}

GO_PROOF_PATHS = {
    "fallback_drops_cap": "internal/airplay/mirror.go",
    "completion_evidence_evicted": "internal/daemon/resolution.go",
    "obsolete_same_codec_group_reused": "internal/daemon/daemon.go",
    "fit_refreshed_information": "internal/airplay/mirror.go",
    "fit_digest_retry": "internal/airplay/mirror.go",
    "completed_pair_checked_after_active_target": "internal/daemon/resolution.go",
    "completion_evicted_when_new_attempt_starts": "internal/daemon/daemon.go",
    "unknown_attempt_returns_retired": "internal/daemon/resolution.go",
}

GO_TEST_CASES = {
    "fallback_drops_cap": (
        "internal/daemon",
        "^TestResolutionFitAfterRefreshFallbackAndDigestRetry$/^fallback$",
    ),
    "fit_refreshed_information": (
        "internal/daemon",
        "^TestResolutionFitAfterRefreshFallbackAndDigestRetry$/^refresh$",
    ),
    "fit_digest_retry": (
        "internal/daemon",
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
    "ready_before_final_handle": (
        "tests/transport/test_doubletake.py::test_capped_final_handle_is_identical_in_ready_result_and_cleanup[False]",
        "tests/transport/test_doubletake.py::test_capped_final_handle_is_identical_in_ready_result_and_cleanup[True]",
    ),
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


def resolution_proof_root(root: Path) -> Path:
    return root.with_name(root.name + "-resolution-proof")


def materialize_go_scope(root: Path, mutation: GuardMutation) -> Path:
    proof_root = resolution_proof_root(root)
    backend = root / "tests" / "backend"
    sys.path.insert(0, str(backend))
    try:
        from carried_target_resolution_proof import materialize_carried_resolution_proof
    finally:
        sys.path.remove(str(backend))
    if not proof_root.exists():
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
        environment["AIRPLAY_RESOLUTION_PROOF_ROOT"] = str(resolution_proof_root(root))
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


def verify_guard(
    root: Path, mutation: GuardMutation, expected_failure: str,
    *, record_path: Path | None = None,
) -> None:
    collect_guard_node(root, mutation)
    nodes = selected_nodes(mutation)
    source_path = mutation_source_path(root, mutation)
    original = source_path.read_bytes()
    baseline = run_guard(root, mutation)
    assert baseline.returncode == 0, baseline.stdout + baseline.stderr
    eligible: list[dict[str, object]] = []
    behavioral_failure: dict[str, object] | None = None
    mutant: subprocess.CompletedProcess[str] | None = None
    try:
        changed_path = apply_mutation(root, mutation)
        assert changed_path == source_path
        if SCOPES[mutation.name][0] == "go":
            package, _case = GO_TEST_CASES[mutation.name]
            built = subprocess.run(
                [shutil.which("go"), "test", "-run", "^$", "."],
                cwd=resolution_proof_root(root) / package,
                env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "CGO_ENABLED": "0", "GOPROXY": "off", "GOSUMDB": "off",
                     "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": ""},
                capture_output=True, text=True, timeout=120, check=False,
            )
            assert built.returncode == 0, built.stdout + built.stderr
        mutant = run_guard(root, mutation)
        output = mutant.stdout + mutant.stderr
        assert mutant.returncode == 1, f"mutant survived or setup failed: {mutation.name}: {output}"
        failures = json.loads((root / "guard-call-report.json").read_text())
        eligible = [item for item in failures if item["nodeid"] in nodes
                    and item["exception_type"] == "AssertionError"]
        assert eligible, output
        if SCOPES[mutation.name][0] == "go":
            behavioral_failure = next(
                (
                    item for item in eligible
                    if go_behavior_failure_matches(
                        item, expected_failure, GO_SELECTED_TESTS[mutation.name],
                    )
                ),
                None,
            )
            assert behavioral_failure is not None, (
                mutation.name, expected_failure, eligible, output,
            )
        else:
            wanted = " ".join(expected_failure.split())
            behavioral_failure = next(
                (
                    item for item in eligible
                    if wanted in " ".join(item["statement"].split())
                ),
                None,
            )
            assert behavioral_failure is not None, failures
    finally:
        source_path.write_bytes(original)
    restored = run_guard(root, mutation)
    assert restored.returncode == 0, restored.stdout + restored.stderr
    if record_path is not None:
        assert behavioral_failure is not None
        record = {
            "name": mutation.name,
            "scope": SCOPES[mutation.name][1],
            "path": mutation.path,
            "anchor": mutation.old,
            "nodes": list(nodes),
            "baseline_exit": baseline.returncode,
            "mutant_exit": mutant.returncode if mutant is not None else None,
            "behavioral_failure": behavioral_failure,
            "restored_exit": restored.returncode,
            "classification": "behavioral_mutant_killed",
        }
        with record_path.open("a", encoding="utf-8") as output:
            output.write(json.dumps(record, sort_keys=True) + "\n")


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
    proof = resolution_proof_root(root)
    package = proof / "internal" / "airplay"
    carried = (package / "resolution.go").read_text(encoding="utf-8")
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
                assert not (resolution_proof_root(first_root)).exists()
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
            manifest = resolution_proof_root(copied_root) / "source-root.txt"
            assert manifest.read_text().strip() == str(copied_root.resolve())
            manifests.append(manifest.read_text())
            derived_markers.append(assert_compiled_source_marker(copied_root, markers[index]))
            verify_guard(copied_root, mutation, EXPECTED_FAILURES[mutation.name])
            if index == 0:
                shutil.rmtree(first_root)
                shutil.rmtree(resolution_proof_root(first_root))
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
            shutil.rmtree(resolution_proof_root(tmp_path / f"source-root-{index}"), ignore_errors=True)


def test_go_mutation_package_mapping_is_complete_and_consistent():
    go_names = tuple(mutation.name for mutation in MUTATIONS
                     if SCOPES[mutation.name][0] == "go")
    assert len(go_names) == len(set(go_names)) == 8
    assert set(go_names) == set(GO_TEST_CASES) == set(GO_PROOF_PATHS) == set(GO_SELECTED_TESTS)
    for name in go_names:
        assert type(GO_TEST_CASES[name]) is tuple and len(GO_TEST_CASES[name]) == 2
        package, selector = GO_TEST_CASES[name]
        assert package == "internal/daemon"
        assert Path(GO_PROOF_PATHS[name]).parent.as_posix() in {"internal/airplay", "internal/daemon"}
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
    proof_root = resolution_proof_root(copied_root)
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


def test_every_guard_has_a_green_baseline_named_kill_and_restored_control(
    tmp_path, tmp_path_factory, request,
):
    assert len({mutation.name for mutation in MUTATIONS}) == len(MUTATIONS)
    assert {mutation.name for mutation in MUTATIONS} == set(EXPECTED_FAILURES)
    assert {mutation.name for mutation in MUTATIONS} == set(SCOPES)
    test_go_mutation_package_mapping_is_complete_and_consistent()
    source_root = Path(__file__).resolve().parents[2]
    record_path = tmp_path / "mutation-records.jsonl"
    record_path.unlink(missing_ok=True)
    for mutation in MUTATIONS:
        copied_root = tmp_path / mutation.name
        shutil.copytree(
            source_root, copied_root,
            ignore=shutil.ignore_patterns(".git", "__pycache__", "*.pyc", ".pytest_cache"),
        )
        try:
            verify_guard(
                copied_root, mutation, EXPECTED_FAILURES[mutation.name],
                record_path=record_path,
            )
        finally:
            shutil.rmtree(copied_root, ignore_errors=True)
            shutil.rmtree(resolution_proof_root(copied_root), ignore_errors=True)
    records = [json.loads(line) for line in record_path.read_text().splitlines()]
    assert record_path.resolve().is_relative_to(tmp_path_factory.getbasetemp().resolve())
    assert len(MUTATIONS) == 27
    assert len(records) == 27
    names = [record["name"] for record in records]
    assert len(names) == 27
    assert len(set(names)) == 27
    assert set(names) == {mutation.name for mutation in MUTATIONS}
    assert all(
        record["baseline_exit"] == 0
        and record["mutant_exit"] == 1
        and record["restored_exit"] == 0
        and record["classification"] == "behavioral_mutant_killed"
        for record in records
    )
    terminalreporter = request.config.pluginmanager.get_plugin("terminalreporter")
    assert terminalreporter is not None
    terminalreporter.write_line(f"MUTATION_RECORDS={record_path.resolve()}")
