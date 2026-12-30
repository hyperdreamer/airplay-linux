from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.backend.test_carried_source_patch import PATCHES, assert_legacy_patch_hashes


def one_trace(
    name: str, *, proof_root: Path | None = None, source_root: Path | None = None,
) -> dict[str, object]:
    from tests.backend.carried_target_resolution_proof import carried_target_resolution_traces

    configured = os.environ.get("AIRPLAY_RESOLUTION_PROOF_ROOT")
    proof_root = proof_root or (Path(configured) if configured else None)
    configured_source = os.environ.get("AIRPLAY_RESOLUTION_SOURCE_ROOT")
    source_root = source_root or (Path(configured_source) if configured_source else None)
    matches = [
        item
        for item in carried_target_resolution_traces(proof_root, source_root=source_root)
        if item["trace"] == name
    ]
    assert len(matches) == 1, (name, matches)
    return matches[0]


def test_materialized_setup_keeps_production_selection(tmp_path) -> None:
    from tests.backend.carried_target_resolution_proof import (
        _resolution_postimages,
        extract_go_declaration,
        materialize_carried_resolution_proof,
    )

    repository = PATCHES.parents[1]
    proof = materialize_carried_resolution_proof(tmp_path / "proof", source_root=repository)
    sources = _resolution_postimages(source_root=repository)
    setup = extract_go_declaration(
        sources["internal/airplay/mirror.go"], "func (c *AirPlayClient) setupMirrorSession(",
    )
    materialized = "\n".join(path.read_text() for path in (proof / "internal/airplay").glob("*.go"))
    assert setup in materialized, "production_setup_selection_missing"
    assert materialized.count("fitted, err := FitVideoSize(candidate, cfg.MaxResolution)") == 1


def test_resolution_materializer_uses_explicit_persistent_source(tmp_path) -> None:
    import importlib.util
    import shutil

    repository = PATCHES.parents[1]
    copied_root = tmp_path / "deleted-import-root"
    copied_root.mkdir()
    helper = copied_root / "proof_helper.py"
    shutil.copy2(repository / "tests/backend/carried_target_resolution_proof.py", helper)
    spec = importlib.util.spec_from_file_location("deleted_resolution_helper", helper)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    shutil.rmtree(copied_root)

    first = module.materialize_carried_resolution_proof(tmp_path / "proof", source_root=repository)
    setup_path = first / "internal/airplay/mirror.go"
    pristine = setup_path.read_bytes()
    setup_path.write_text("caller mutation")
    second = module.materialize_carried_resolution_proof(first, source_root=repository)
    assert second == first
    assert setup_path.read_bytes() == pristine
    assert (second / "source-root.txt").read_text().strip() == str(repository.resolve())
    assert_legacy_patch_hashes()


def test_target_resolution_patch_executes_carried_contract() -> None:
    assert_legacy_patch_hashes()
    patch = PATCHES / "0005-target-resolution.patch"
    assert patch.is_file(), "target-resolution producer patch is required"

    from tests.backend.carried_target_resolution_proof import carried_target_resolution_traces

    traces = carried_target_resolution_traces()
    assert {item["trace"] for item in traces} >= {
        "fit_landscape",
        "fit_portrait",
        "fit_small_rejected",
        "fit_odd_candidate",
        "auto_identity_odd_candidate",
        "refresh_preserves_cap",
        "fallback_preserves_cap",
        "digest_preserves_cap",
        "active_stopped",
        "failure_acknowledged",
        "already_retired",
        "attempt_mismatch",
        "lost_reply_newer_attempt",
        "changed_fitted_key",
        "status_actual_size",
        "disconnect_outcomes",
        "cleanup_timeout_retry",
        "candidate_codec_equivalence",
        "h264_unusable_sps_refused",
        "hevc_unusable_format_refused",
        "resolution_aliases_refused",
        "attempt_target_required",
        "cli_attempt_target_required",
    }
    assert_legacy_patch_hashes()


def test_refresh_preserves_cap_trace() -> None:
    trace = one_trace("refresh_preserves_cap")
    assert trace["attempt_id"] == trace["expected_attempt_id"]
    assert trace["maximum_width"] == 1920 and trace["maximum_height"] == 1080
    assert trace["effective_width"] == 1920 and trace["effective_height"] == 1080
    assert trace["codec"] == "h264" and trace["raw_candidate_width"] == 3840
    assert trace["setup_calls"] == 1 and trace["refreshes"] == 1


def test_fallback_preserves_cap_trace() -> None:
    trace = one_trace("fallback_preserves_cap")
    assert trace["attempt_id"] == trace["expected_attempt_id"]
    assert trace["maximum_width"] == 1920 and trace["maximum_height"] == 1080
    assert trace["effective_width"] == 1920 and trace["effective_height"] == 1080
    assert trace["codec"] == "h264" and trace["raw_candidate_width"] == 3840
    assert trace["setup_calls"] == 1 and trace["refreshes"] == 1


def test_digest_preserves_cap_trace() -> None:
    trace = one_trace("digest_preserves_cap")
    assert trace["attempt_id"] == trace["expected_attempt_id"]
    assert trace["maximum_width"] == 1920 and trace["maximum_height"] == 1080
    assert trace["digest_effective_width"] == 1920 and trace["digest_effective_height"] == 1080
    assert trace["codec"] == "h264" and trace["raw_candidate_width"] == 32768
    assert trace["setup_calls"] == 2 and trace["refreshes"] == 2


def test_changed_fitted_key_refuses_old_group_trace() -> None:
    trace = one_trace("changed_fitted_key")
    assert trace["old_group_id"] != trace["new_group_id"]
    assert trace["unaffected_member_group_id"] == trace["old_group_id"]
    assert trace["attempt_id"] == "00000000-0000-4000-8000-000000000001"
    assert trace["codec"] == "h264"
    assert (trace["effective_width"], trace["effective_height"]) == (1280, 720)


def test_lost_reply_newer_attempt_trace(tmp_path) -> None:
    from tests.backend.carried_target_resolution_proof import (
        extract_go_declaration, materialize_carried_resolution_proof,
    )

    configured = os.environ.get("AIRPLAY_RESOLUTION_PROOF_ROOT")
    configured_source = os.environ.get("AIRPLAY_RESOLUTION_SOURCE_ROOT")
    source_root = Path(configured_source) if configured_source else PATCHES.parents[1]
    proof_root = (
        Path(configured) if configured else materialize_carried_resolution_proof(
            tmp_path / "proof", source_root=source_root,
        )
    )
    test_path = proof_root / "internal/daemon/carried_test.go"
    original = test_path.read_bytes()
    source = original.decode("utf-8")
    declaration = extract_go_declaration(
        source, "func TestDisconnectAttemptLostReplyThenNewerAttempt(",
    )
    direct_insertion = (
        '\tentry := resolutionTestEntry(target, newer, make(chan struct{}))\n'
        '\tclose(entry.streamDone)\n'
        '\tdaemon.streams[target] = entry'
    )
    connected_attempt = '''\tconnected := daemon.handleConnect(Request{
        Cmd: "connect", Target: target, AttemptID: newer,
        MaxResolution: &airplay.VideoSize{Width: 1920, Height: 1080},
    })
    if !connected.OK {
        t.Fatal("newer_attempt_connect_refused")
    }
    t.Cleanup(func() {
        daemon.handleDisconnect(Request{Cmd: "disconnect", Target: target, AttemptID: newer, ResolutionFailureAck: true})
        daemon.streamWorkers.Wait()
    })
    daemon.mu.Lock()
    entry := daemon.streams[target]
    daemon.mu.Unlock()
    if entry == nil || entry.attemptID != newer {
        t.Fatal("newer_attempt_not_published")
    }'''
    assert declaration.count(direct_insertion) == 1
    assert source.count(declaration) == 1
    changed = declaration.replace(direct_insertion, connected_attempt, 1)
    try:
        test_path.write_text(source.replace(declaration, changed, 1), encoding="utf-8")
        trace = one_trace("lost_reply_newer_attempt", proof_root=proof_root, source_root=source_root)
    finally:
        test_path.write_bytes(original)
    assert trace["disconnect_outcome"] == "already_retired"
    assert trace["active_attempt_id"] == trace["newer_attempt_id"]
    assert trace["newer_resources_unchanged"] is True


def test_unknown_attempt_mismatch_trace() -> None:
    trace = one_trace("unknown_attempt")
    assert trace["disconnect_outcome"] == "attempt_mismatch"
    assert trace["newer_resources_unchanged"] is True


def test_resolution_decode_failure_envelope_trace() -> None:
    assert one_trace("invalid_input_envelope")["trace"] == "invalid_input_envelope"


def test_legacy_disconnect_completion_trace() -> None:
    assert one_trace("legacy_completion")["trace"] == "legacy_completion"


def test_setup_failure_joins_cleanup_trace() -> None:
    assert one_trace("setup_failure_joined")["trace"] == "setup_failure_joined"


@pytest.mark.parametrize("mode", ("natural", "newer_attempt", "explicit_stop"))
def test_late_setup_resolution_failure_trace(mode: str) -> None:
    trace = one_trace(f"late_setup_{mode}")
    attempt = "00000000-0000-4000-8000-000000000001"
    assert trace["attempt_id"] == attempt
    assert (trace["maximum_width"], trace["maximum_height"]) == (2, 2)
    assert (trace["prepared_width"], trace["prepared_height"]) == (2, 2)
    assert trace["setup_calls"] == 2 and trace["refreshes"] == 2
    acknowledgement = trace["acknowledgement"]
    assert acknowledgement["ok"] is True
    assert acknowledgement["target"] == "192.0.2.10"
    assert acknowledgement["attempt_id"] == attempt
    if mode == "explicit_stop":
        assert trace["completed_before_ack"] is True
        assert "resolution_failures" not in trace["status"]
        assert acknowledgement["disconnect_outcome"] == "active_stopped"
    else:
        assert trace["completed_before_ack"] is False
        assert trace["status"]["resolution_failures"] == [{
            "target": "192.0.2.10", "attempt_id": attempt, "code": "resolution_unsupported",
        }]
        assert acknowledgement["disconnect_outcome"] == "failure_acknowledged"
    if mode == "newer_attempt":
        assert trace["newer_resources_unchanged"] is True
        assert trace["status"]["streams"][0]["attempt_id"] == "B"
        assert acknowledgement["state"] == "streaming"
        assert acknowledgement["streams"][0]["attempt_id"] == "B"


def test_encoded_resolution_failure_trace() -> None:
    assert one_trace("encoded_resolution_failure")["trace"] == "encoded_resolution_failure"


def test_setup_effective_size_trace() -> None:
    trace = one_trace("setup_effective_size")
    assert (trace["effective_width"], trace["effective_height"]) == (1000, 562)


def test_h264_encoded_size_trace() -> None:
    assert one_trace("h264_actual_size")["trace"] == "h264_actual_size"


def test_hevc_encoded_size_trace() -> None:
    assert one_trace("hevc_actual_size")["trace"] == "hevc_actual_size"


def test_status_actual_size_trace() -> None:
    trace = one_trace("status_actual_size")
    assert trace["source_width"] == 1920
    assert trace["source_height"] == 1080
    assert trace["effective_width"] == 1000
    assert trace["effective_height"] == 562
    assert trace["video_width"] == 996
    assert trace["video_height"] == 560
    assert trace["video_width"] <= trace["effective_width"]
    assert trace["video_height"] <= trace["effective_height"]


def test_disconnect_outcome_traces_are_exact() -> None:
    expected = [
        (True, "active_stopped", "00000000-0000-4000-8000-000000000001"),
        (True, "failure_acknowledged", "00000000-0000-4000-8000-000000000001"),
        (True, "already_retired", "00000000-0000-4000-8000-000000000001"),
        (False, "attempt_mismatch", "00000000-0000-4000-8000-000000000001"),
    ]
    trace = one_trace("disconnect_outcomes")
    assert len(trace["outcomes"]) == len(expected)
    for envelope, (ok, outcome, attempt_id) in zip(trace["outcomes"], expected, strict=True):
        assert envelope["ok"] is ok
        assert envelope["disconnect_outcome"] == outcome
        assert envelope["target"] == "192.0.2.10"
        assert envelope["attempt_id"] == attempt_id


def test_resolution_failure_trace_is_published_after_cleanup() -> None:
    trace = one_trace("failure_published_after_cleanup")
    assert trace["cleanup_finished"] is True
    assert trace["failure_code"] == "resolution_unsupported"
    assert trace["attempt_id"] == "00000000-0000-4000-8000-000000000001"
    assert trace["status"]["resolution_failures"] == [{
        "target": "192.0.2.10",
        "attempt_id": "00000000-0000-4000-8000-000000000001",
        "code": "resolution_unsupported",
    }]


def test_hevc_unusable_format_publishes_correlated_resolution_refusal() -> None:
    trace = one_trace("hevc_unusable_format_refused")
    attempt = "00000000-0000-4000-8000-000000000001"
    assert trace["attempt_id"] == attempt
    assert trace["completed"] is False
    assert trace["status"].get("streams", []) == []
    assert trace["status"]["resolution_failures"] == [{
        "target": "192.0.2.10",
        "attempt_id": attempt,
        "code": "resolution_unsupported",
    }]


def test_resolution_fixtures_match_producer_envelopes() -> None:
    import json

    streaming = json.loads((PATCHES.parents[1] / "tests/fixtures/backend/status-target-resolution-streaming.json").read_text())
    failure = json.loads((PATCHES.parents[1] / "tests/fixtures/backend/status-target-resolution-failure.json").read_text())
    outcomes = json.loads((PATCHES.parents[1] / "tests/fixtures/backend/disconnect-target-resolution-outcomes.json").read_text())

    status_trace = one_trace("status_actual_size")
    failure_trace = one_trace("failure_published_after_cleanup")
    outcome_trace = one_trace("disconnect_outcomes")
    assert streaming == status_trace["status"]
    assert failure == failure_trace["status"]
    assert outcomes == outcome_trace["outcomes"]
    assert streaming["streams"][0]["effective_width"] == status_trace["effective_width"]
    assert streaming["streams"][0]["video_width"] == status_trace["video_width"]
    assert failure["resolution_failures"][0]["code"] == failure_trace["failure_code"]
