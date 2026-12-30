"""Contract negotiation tests for the published doubletake surface."""

from __future__ import annotations

import asyncio
import json
import re
from dataclasses import replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import pytest

import airplay_linux.backend.contract as backend_contract

from airplay_linux.backend.contract import (
    BackendFeatures,
    BackendSource,
    BackendStream,
    DevicesReply,
    DisconnectReply,
    StatusReply,
    _decode_source,
    decode_devices,
    decode_status,
    features_from_help,
    probe_backend,
)
from airplay_linux.domain.ports import CommandOutput, CommandSpec
from airplay_linux.domain.resources import Err, ErrorCode, Ok, Size
from .target_resolution_fixture import load_target_resolution_help


FIXTURES = Path(__file__).parents[1] / "fixtures" / "backend"


@pytest.fixture
def volume_help():
    sender = (FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    old = "  connect [target] [PIN-or-password]  Start mirroring (to target IP, or first free device)"
    new = (
        "  connect [target] [--audio on|off] [--volume <0-100>] [PIN-or-password]  Start mirroring (to target IP, or first free device)\n"
        "  volume <0-100> [target]             Set mirrored audio level (all streams, or only the given IP)\n"
        "  audio off [target]                  Close mirrored audio (all streams, or only the given IP)"
    )
    assert ctl.count(old) == 1
    return sender, ctl.replace(old, new), frozenset({
        "capabilities-v1", "status-source", "status-source-complete", "target-volume",
    })


def test_volume_surface_retains_source_profile(volume_help):
    sender, ctl, tokens = volume_help
    features = features_from_help(sender, ctl, advertised=tokens)
    assert features.profile == "doubletake-0.5+source"
    assert features.target_volume is True
    assert features.source_reporting_complete is True
    assert features.owned_daemon_control is False
    assert features.target_mute is True and features.multi_target is True
    for name in ("foreground_control", "owner_handshake", "physical_source", "virtual_source",
                 "target_bound_pairing", "keyring", "provisional_commit", "audio_restart"):
        assert getattr(features, name) is False


@pytest.mark.parametrize("sender_name,profile,source", [
    ("doubletake-0.5-help.txt", "doubletake-0.5", False),
    ("doubletake-0.5-source-help.txt", "doubletake-0.5+source", True),
])
@pytest.mark.parametrize("complete", [False, True])
def test_volume_surface_requires_no_new_profile_or_sender_flags(volume_help, sender_name, profile, source, complete):
    _, ctl, tokens = volume_help
    if not complete:
        tokens -= {"status-source-complete"}
    features = features_from_help((FIXTURES / sender_name).read_text(), ctl, advertised=tokens)
    assert features.profile == profile and features.target_volume is True
    assert features.source_reporting is source
    assert features.source_reporting_complete is (source and complete)


@pytest.mark.parametrize("removed", [
    {"target-volume"}, {"capabilities-v1"}, {"status-source"},
    {"capabilities-v1", "status-source", "target-volume", "status-source-complete"},
])
def test_volume_partial_advertisement_refuses_whole_surface(volume_help, removed):
    sender, ctl, tokens = volume_help
    features = features_from_help(sender, ctl, advertised=tokens - removed)
    assert features.profile == "doubletake-unknown"
    assert all(getattr(features, name) is False for name in features.__dataclass_fields__
               if name not in ("profile", "version"))


@pytest.mark.parametrize("sender_name", ["doubletake-0.5-help.txt", "doubletake-0.5-source-help.txt"])
def test_volume_token_on_legacy_table_refuses_incoherent_pair(volume_help, sender_name):
    _, _, tokens = volume_help
    features = features_from_help((FIXTURES / sender_name).read_text(),
        (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text(), advertised=tokens)
    assert features.profile == "doubletake-unknown" and features.target_volume is False


@pytest.mark.parametrize("row", ["volume", "audio"])
@pytest.mark.parametrize("replacement", [
    "only the given host", "not only the given IP", "target ignored; only the given IP",
    "only the given IP is unsupported", "all streams",
])
def test_volume_each_new_row_requires_its_own_affirmative_scope(volume_help, row, replacement):
    sender, ctl, tokens = volume_help
    lines = ctl.splitlines()
    original = next(line for line in lines if line.startswith(f"  {row} "))
    changed = original.replace("only the given IP", replacement)
    assert changed != original
    ctl = ctl.replace(original, changed)
    features = features_from_help(sender, ctl, advertised=tokens)
    assert features.profile == "doubletake-unknown"
    assert features.target_volume is False


@pytest.mark.parametrize("old,new", [
    ("off [target]", "on [target]"), ("off [target]", "[target] off"),
    ("<0-100> [target]", "[target] <0-100>"),
    ("[--audio on|off] [--volume <0-100>]", "[--volume <0-100>] [--audio on|off]"),
    ("[--audio on|off] ", ""),
])
def test_volume_wrong_operand_signature_refuses(volume_help, old, new):
    sender, ctl, tokens = volume_help
    assert old in ctl
    features = features_from_help(sender, ctl.replace(old, new), advertised=tokens)
    assert features.profile == "doubletake-unknown" and features.target_volume is False


@pytest.mark.parametrize("row", ["audio", "volume"])
def test_volume_missing_new_row_refuses_half_installation(volume_help, row):
    sender, ctl, tokens = volume_help
    ctl = "\n".join(line for line in ctl.splitlines() if not line.startswith(f"  {row} "))
    features = features_from_help(sender, ctl, advertised=tokens)
    assert features.profile == "doubletake-unknown" and features.target_volume is False


def test_volume_unknown_tokens_grant_nothing_and_legacy_omission_stays_false(volume_help):
    sender, ctl, tokens = volume_help
    features = features_from_help(sender, ctl, advertised=tokens | {"owned-daemon", "arbitrary"})
    assert features.target_volume and not features.owned_daemon_control
    legacy = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    source = features_from_help(sender, legacy, advertised=tokens - {"target-volume"})
    assert source.profile == "doubletake-0.5+source" and source.target_volume is False
    missing = features_from_help(sender, legacy)
    assert missing.profile == "doubletake-unknown" and missing.target_volume is False


@pytest.mark.parametrize("bad", [0, 1, "true", None])
def test_volume_feature_rejects_nonboolean_gate(volume_help, bad):
    sender, ctl, tokens = volume_help
    with pytest.raises(TypeError, match="backend capability target_volume must be a boolean"):
        replace(features_from_help(sender, ctl, advertised=tokens), target_volume=bad)



@pytest.fixture
def volume_status():
    payload = json.loads((FIXTURES / "status-0.5.json").read_text())
    stream = dict(payload["streams"][1])
    stream["audio_muted"] = False
    return {
        "ok": True, "state": "streaming", "has_audio": True, "audio_muted": False,
        "device": stream["device"], "device_ip": stream["device_ip"], "streams": [stream],
    }


@pytest.mark.parametrize("n", [None, 0, 1, 100])
@pytest.mark.parametrize("state", [None, "unrequested", "pending", "applied", "refused"])
def test_volume_status_preserves_absence_zero_and_states(volume_status, n, state):
    stream = volume_status["streams"][0]
    if n is not None:
        stream["volume"] = n
    if state is not None:
        stream["volume_state"] = state
    decoded = decode_status(volume_status)
    if state == "applied" and n is None:
        assert isinstance(decoded, Err) and decoded.error.code is ErrorCode.dependency_incompatible
        return
    assert isinstance(decoded, StatusReply)
    assert decoded.streams[0].volume == n
    assert decoded.streams[0].volume_state == state
    assert decoded.streams[0].audio_closed is None
    assert not hasattr(decoded, "volume") and not hasattr(decoded, "audio_closed")


@pytest.mark.parametrize("field,bad", [
    ("volume", None), ("volume", True), ("volume", False), ("volume", "30"),
    ("volume", 30.0), ("volume", -1), ("volume", 101), ("volume", []), ("volume", {}),
    ("volume_state", None), ("volume_state", True), ("volume_state", 0),
    ("volume_state", "unknown"), ("volume_state", "Applied"), ("volume_state", []),
    ("audio_closed", None), ("audio_closed", 0), ("audio_closed", 1),
    ("audio_closed", "false"), ("audio_closed", []),
])
def test_volume_status_refuses_present_invalid_members(volume_status, field, bad):
    volume_status["streams"][0][field] = bad
    decoded = decode_status(volume_status)
    assert isinstance(decoded, Err) and decoded.error.code is ErrorCode.dependency_incompatible


@pytest.mark.parametrize("closed", [False, True])
def test_volume_status_strict_audio_latch_is_per_stream(volume_status, closed):
    first = volume_status["streams"][0]
    first.update(volume=0, volume_state="applied", audio_closed=closed)
    volume_status["streams"].append({
        "device": "Other", "device_ip": "192.0.2.20", "state": "streaming",
        "has_audio": True, "audio_muted": False,
    })
    decoded = decode_status(volume_status)
    assert isinstance(decoded, StatusReply)
    a, b = decoded.streams
    assert (a.volume, a.volume_state, a.audio_closed) == (0, "applied", closed)
    assert (b.volume, b.volume_state, b.audio_closed) == (None, None, None)


def test_volume_status_never_borrows_foreign_or_aggregate_evidence(volume_status):
    volume_status.update(volume=30, volume_state="applied", audio_closed=True)
    first = volume_status["streams"][0]
    first["volume_state"] = "applied"
    volume_status["streams"].append({
        "device": "Other", "device_ip": "192.0.2.20", "state": "streaming",
        "has_audio": True, "audio_muted": False, "volume": 30,
        "volume_state": "applied", "audio_closed": True,
    })
    assert isinstance(decode_status(volume_status), Err)
    del first["volume_state"]
    decoded = decode_status(volume_status)
    assert isinstance(decoded, StatusReply)
    assert decoded.streams[0].volume is decoded.streams[0].volume_state is decoded.streams[0].audio_closed is None
    assert decoded.streams[1].volume == 30 and decoded.streams[1].audio_closed is True


@pytest.mark.parametrize("change", [
    {"volume": True}, {"volume": 1.0}, {"volume": "30"}, {"volume": -1}, {"volume": 101},
    {"volume_state": True}, {"volume_state": "invalid"}, {"volume_state": "applied"},
    {"audio_closed": 1}, {"audio_closed": "true"},
])
def test_volume_stream_constructor_matches_decoder_validation(change):
    with pytest.raises((TypeError, ValueError)):
        BackendStream(device="TV", target="192.0.2.10", state="streaming",
                      has_audio=True, audio_muted=False, **change)


def test_volume_optional_constructor_supports_legacy_and_zero():
    legacy = BackendStream(device="TV", target="192.0.2.10", state="streaming",
                           has_audio=True, audio_muted=False)
    assert legacy.volume is legacy.volume_state is legacy.audio_closed is None
    zero = replace(legacy, volume=0, volume_state="applied", audio_closed=False)
    assert zero.volume == 0 and zero.audio_closed is False


def test_source_position_must_be_present_and_integral():
    from airplay_linux.backend.contract import BackendStream

    source = {"type": 1, "width": 1920, "height": 1080, "x": 0, "y": -1080, "has_position": True}
    decoded = _decode_source(source)
    assert decoded == BackendSource(type=1, width=1920, height=1080, x=0, y=-1080)
    assert BackendStream(
        device="DP-1", target="192.0.2.1", state="streaming",
        has_audio=False, audio_muted=False,
    ).source is None
    for axis in ("x", "y"):
        missing = {key: value for key, value in source.items() if key != axis}
        assert isinstance(_decode_source(missing), Err)
        for bad in (None, True, False, "0", 0.5):
            assert isinstance(_decode_source({**source, axis: bad}), Err)
    for invalid in (
        None,
        [],
        {**source, "extra": 1},
        {**source, "width": 0},
        {**source, "type": 0},
        {**source, "type": 2**32},
    ):
        assert isinstance(_decode_source(invalid), Err)


def test_source_position_availability_is_required():
    source = {"type": 1, "width": 1920, "height": 1080, "x": 0, "y": 0, "has_position": True}
    assert _decode_source(source) == BackendSource(type=1, width=1920, height=1080, x=0, y=0)
    assert isinstance(_decode_source({key: value for key, value in source.items() if key != "has_position"}), Err)
    positionless = _decode_source({
        "type": 1, "width": 1920, "height": 1080, "has_position": False,
    })
    assert positionless == BackendSource(
        type=1, width=1920, height=1080, x=None, y=None, has_position=False,
    )
    assert isinstance(_decode_source({**source, "has_position": False}), BackendSource)
    for unavailable in (None, 0, 1, "true", [], {}):
        assert isinstance(_decode_source({**source, "has_position": unavailable}), Err)
    assert isinstance(_decode_source({"Type": 1, "Width": 1920, "Height": 1080, "X": 0, "Y": 0}), Err)


def test_status_stream_source_absence_and_positionless_source_are_preserved():
    status = {
        "ok": True, "state": "streaming", "has_audio": False, "audio_muted": False,
        "device": "DP-1", "device_ip": "192.0.2.1",
        "streams": [{
            "device": "DP-1", "device_ip": "192.0.2.1", "state": "streaming",
            "has_audio": False, "audio_muted": False,
        }],
    }
    absent = decode_status(status)
    assert isinstance(absent, StatusReply)
    assert absent.streams[0].source is None

    positionless_status = {
        **status,
        "streams": [{
            **status["streams"][0],
            "source": {
                "type": 1, "width": 1920, "height": 1080,
                "has_position": False,
            },
        }],
    }
    positionless = decode_status(positionless_status)
    assert isinstance(positionless, StatusReply)
    assert positionless.streams[0].source == BackendSource(
        type=1, width=1920, height=1080, x=None, y=None, has_position=False,
    )


def test_status_stream_source_uses_the_published_go_field_names():
    decoded = decode_status({
        "ok": True, "state": "streaming", "has_audio": False, "audio_muted": False,
        "device": "DP-1", "device_ip": "192.0.2.1",
        "streams": [{
            "device": "DP-1", "device_ip": "192.0.2.1", "state": "streaming",
            "has_audio": False, "audio_muted": False,
            "source": {"type": 1, "width": 1920, "height": 1080, "x": -1920, "y": 0, "has_position": True},
        }],
    })
    assert isinstance(decoded, StatusReply)
    assert decoded.streams[0].source == BackendSource(
        type=1, width=1920, height=1080, x=-1920, y=0,
    )

    sender = (FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    for tokens, complete in (
        (frozenset({"capabilities-v1", "status-source"}), False),
        (frozenset({"capabilities-v1", "status-source", "status-source-complete"}), True),
        (frozenset({"capabilities-v1", "status-source-complete"}), False),
    ):
        features = features_from_help(sender, ctl, advertised=tokens)
        assert features.source_reporting is complete or "status-source" in tokens
        assert features.source_reporting_complete is complete
        assert type(features.source_reporting_complete) is bool


def test_legacy_help_does_not_prove_safe_sources_or_pairing():
    features = features_from_help(
        "-socket path\n-cred-backend string\n-daemonize",
        "connect [target] [PIN-or-password]\npin <PIN-or-password>",
    )
    assert not features.physical_source
    assert not features.provisional_commit
    assert not features.owner_handshake
    assert not features.target_bound_pairing
    assert not features.keyring


def test_published_help_keeps_documented_target_controls_but_fails_closed_on_private_obligations():
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()

    features = features_from_help(sender, ctl)

    assert features.multi_target
    assert features.target_mute
    assert not features.foreground_control
    assert not features.owner_handshake
    assert not features.physical_source
    assert not features.virtual_source
    assert not features.audio_restart
    assert not features.provisional_commit
    assert not features.cancel_pairing
    assert not features.revoke_pairing
    assert not features.query_modes


def test_status_fixtures_are_exact_published_response_objects():
    """A conformance fixture must be a response the pinned daemon can emit.

    ``internal/daemon/daemon.go`` defines the response members; provenance lives
    in this repository's documentation, not inside the captured body, because a
    response object with invented top-level members is not source-conformant.
    """
    published = {
        "ok", "state", "device", "device_ip", "has_audio", "audio_muted",
        "needs_pin", "needs_credential", "credential_kind", "error",
        "devices", "streams",
    }
    published_stream = {
        "device", "device_ip", "state", "has_audio", "audio_muted",
        "credential_kind",
    }

    for name in ("status-0.5.json", "status-0.5-password.json"):
        payload = json.loads((FIXTURES / name).read_text())
        assert set(payload) <= published, f"{name} has non-response members"
        for stream in payload["streams"]:
            assert set(stream) <= published_stream, f"{name} has a non-StreamInfo member"
        assert not isinstance(decode_status(payload), Err), f"{name} must decode"


def test_status_fixtures_obey_the_published_projection_rules():
    """Reproduce ``statusResponseLocked`` and require each fixture to match it.

    Streams are sorted by device IP; the legacy device and audio fields come from
    the first *streaming* entry; the device and credential fields are then
    overwritten from the first *pin_required* entry, and ``needs_pin`` /
    ``needs_credential`` / ``credential_kind`` derive from that waiting entry
    alone.  A fixture that no build of the pinned daemon can produce certifies
    an impossible response.
    """
    for name in ("status-0.5.json", "status-0.5-password.json"):
        payload = json.loads((FIXTURES / name).read_text())
        streams = sorted(payload["streams"], key=lambda stream: stream["device_ip"])

        state = "idle"
        if any(stream["state"] == "pin_required" for stream in streams):
            state = "pin_required"
        elif any(stream["state"] == "streaming" for stream in streams):
            state = "streaming"
        elif any(stream["state"] == "connecting" for stream in streams):
            state = "connecting"

        device = device_ip = credential_kind = None
        has_audio = audio_muted = False
        for stream in streams:
            if stream["state"] == "streaming":
                device, device_ip = stream["device"], stream["device_ip"]
                has_audio, audio_muted = stream["has_audio"], stream["audio_muted"]
                break
        for stream in streams:
            if stream["state"] == "pin_required":
                device, device_ip = stream["device"], stream["device_ip"]
                credential_kind = stream.get("credential_kind") or "pin"
                break

        assert payload["state"] == state, name
        assert payload.get("device") == device, name
        assert payload.get("device_ip") == device_ip, name
        assert payload["has_audio"] == has_audio, name
        assert payload["audio_muted"] == audio_muted, name
        assert payload.get("credential_kind") == credential_kind, name
        assert payload.get("needs_credential", False) is (credential_kind is not None), name
        assert payload.get("needs_pin", False) is (credential_kind == "pin"), name
        # Only a waiting stream may carry a credential kind (omitempty).
        for stream in streams:
            if stream["state"] != "pin_required":
                assert "credential_kind" not in stream, name


def test_published_help_fixtures_are_verbatim_help_captures():
    """The committed help fixtures must be what the pinned release prints.

    The pinned 0.5.0 binaries print no version banner and have no ``--version``
    flag: ``doubletake --help`` is Go's flag package usage block and
    ``doubletake-ctl --help`` is a hand-written usage string.  A fixture holding
    a ``doubletake 0.5.0`` line is therefore not a capture, and a decoder that
    requires such a banner can never verify the very release it pins.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()

    assert sender.startswith("Usage of "), sender.splitlines()[:1]
    assert ctl.startswith("Usage: doubletake-ctl "), ctl.splitlines()[:1]
    for text in (sender, ctl):
        assert not re.search(r"(?im)^\s*doubletake(?:-ctl)?\s+v?\d", text), (
            "the pinned release prints no version banner"
        )
    # Go's flag package indents each description with a single tab.
    assert any(line.startswith("    \t") for line in sender.splitlines())


def test_captured_help_proves_the_documented_public_surface():
    """The release's own usage text proves its documented control surface.

    Capability proof must rest on affirmative declarations in the pinned
    release's output, not on a version banner it never prints.  Everything the
    application needs privately (ownership, source typing, trust transactions)
    stays false regardless, because public help cannot prove it.
    """
    features = features_from_help(
        (FIXTURES / "doubletake-0.5-help.txt").read_text(),
        (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text(),
    )

    assert features.multi_target
    assert features.target_mute
    assert features.audio_probe
    assert not features.foreground_control
    assert not features.owner_handshake
    assert not features.physical_source
    assert not features.virtual_source
    assert not features.audio_restart
    assert not features.keyring
    assert not features.provisional_commit
    assert not features.cancel_pairing
    assert not features.revoke_pairing
    assert not features.query_modes


def test_a_merely_mentioned_or_negated_contract_proves_nothing():
    """Only an affirmative usage-table row proves a command."""
    sender = "Usage of doubletake:\n  -socket string\n    \tUnix socket path\n"
    ctl = (
        "Usage: doubletake-ctl [-socket path] <command> [args]\n\n"
        "Unsupported commands:\n"
        "  status\n  discover\n  devices\n  connect [target]\n"
        "  disconnect [target]\n  mute [target]\n  unmute [target]\n"
        "  all streams, or only the given IP\n"
        "  -socket path\n"
    )

    features = features_from_help(sender, ctl)

    assert not features.multi_target
    assert not features.target_mute
    assert not features.audio_probe
    assert features.profile == "doubletake-unknown"


def test_a_cleanly_parsed_but_different_flag_set_is_not_the_pinned_release():
    """Parsing successfully is not proof: the surface must match exactly.

    A later release that adds one flag still emits a perfectly valid Go usage
    block, so a decoder that gates on parseability alone would verify it and
    enable capabilities the pinned release never proved.  Only equality with
    the transcribed surface is evidence.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    later_release = sender.replace(
        "  -bitrate int",
        "  -adaptive int\n    \tAdaptive mode\n  -bitrate int",
        1,
    )
    assert later_release != sender

    features = features_from_help(later_release, ctl)

    assert features.profile == "doubletake-unknown"
    assert not features.multi_target
    assert not features.target_mute
    assert not features.audio_probe


def test_an_unparseable_row_inside_the_commands_table_unverifies_the_table():
    """A partially readable table is not a proof of the table's contents.

    Skipping a row that does not fit the usage grammar would let a truncated,
    mangled, or hand-edited capture pass as the pinned surface merely because
    the remaining rows happen to be familiar.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    mangled = ctl.replace(
        "  devices                             List cached discovered devices\n",
        "  devices                             List cached discovered devices\n"
        "  frobnicate\n",
        1,
    )
    assert mangled != ctl

    features = features_from_help(sender, mangled)

    assert features.profile == "doubletake-unknown"
    assert not features.multi_target
    assert not features.target_mute
    assert not features.audio_probe


def test_target_scoped_rows_without_the_scope_statement_do_not_prove_scope():
    """A ``[target]`` argument alone does not prove other streams are untouched.

    The published usage states that these commands address only the given IP.
    Without that statement the same rows could mean "target, or every stream",
    so per-target mute and concurrent multi-target control stay unproven even
    though the rest of the surface matches the pinned release exactly.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    unscoped = ctl.replace("all streams, or only the given IP", "a stream")
    assert unscoped != ctl
    assert "only the given IP" not in unscoped

    features = features_from_help(sender, unscoped)

    # The surface itself is still recognised: only the scope claim is withdrawn.
    assert features.profile == "doubletake-0.5"
    assert features.audio_probe
    assert not features.multi_target
    assert not features.target_mute


@pytest.mark.parametrize(
    ("published_summary", "contradictory_summary"),
    [
        (
            "Mute mirrored audio (all streams, or only the given IP)",
            "Mute all streams; target is ignored",
        ),
        (
            "Unmute mirrored audio (all streams, or only the given IP)",
            "Unmute all streams; target is ignored",
        ),
    ],
)
def test_mute_scope_evidence_is_bound_to_each_operation_row(
    published_summary: str, contradictory_summary: str,
):
    """Disconnect's target wording cannot prove mute or unmute scope."""
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    mutated = ctl.replace(published_summary, contradictory_summary, 1)
    assert mutated != ctl

    features = features_from_help(sender, mutated)

    assert features.profile == "doubletake-0.5"
    assert features.audio_probe
    assert not features.multi_target
    assert not features.target_mute



def test_status_fixture_decodes_only_typed_public_fields():
    status = json.loads((FIXTURES / "status-0.5.json").read_text())
    decoded = decode_status(status)

    assert decoded.state == "pin_required"
    assert decoded.device == "Bedroom"
    assert decoded.target == "192.0.2.10"
    assert decoded.needs_credential
    assert decoded.needs_pin
    assert decoded.credential_kind == "pin"
    # Legacy device/target fields select the waiting stream, while aggregate
    # audio fields remain from the first streaming stream.
    assert decoded.has_audio is True
    assert decoded.audio_muted is True
    assert len(decoded.streams) == 2
    assert decoded.streams[0].target == "192.0.2.10"
    assert decoded.streams[0].credential_kind == "pin"
    assert decoded.streams[1].target == "192.0.2.11"
    assert decoded.streams[1].audio_muted is True
    assert decoded.error is None


def test_source_conformant_password_status_uses_the_waiting_stream():
    status = json.loads((FIXTURES / "status-0.5-password.json").read_text())
    decoded = decode_status(status)

    assert decoded.state == "pin_required"
    assert decoded.device == "Office"
    assert decoded.target == "192.0.2.12"
    assert decoded.needs_credential
    assert not decoded.needs_pin
    assert decoded.credential_kind == "password"
    assert decoded.has_audio is True
    assert decoded.audio_muted is False
    assert decoded.streams[0].credential_kind == "password"


def test_omitted_devices_is_the_published_empty_success_response():
    decoded = decode_devices({"ok": True, "state": "idle"})

    assert isinstance(decoded, DevicesReply)
    assert decoded.devices == ()


def test_explicitly_malformed_devices_is_not_treated_as_empty():
    result = decode_devices({"ok": True, "state": "idle", "devices": None})

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


def test_credentials_are_only_valid_on_waiting_streams():
    result = decode_status({
        "ok": True,
        "state": "streaming",
        "has_audio": True,
        "audio_muted": False,
        "streams": [{
            "device": "Living Room",
            "device_ip": "192.0.2.10",
            "state": "streaming",
            "has_audio": True,
            "audio_muted": False,
            "credential_kind": "password",
        }],
    })

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


def test_help_negations_and_unknown_versions_never_enable_capabilities():
    features = features_from_help(
        "doubletake 99.1.0\\nUnsupported: foreground owner-token instance-uuid handshake "
        "physical source connector verify keyring transaction provisional commit pairing "
        "cancel-pairing revoke-pairing query-modes",
        "Unsupported: status discover devices connect disconnect [target] mute [target] "
        "unmute [target] target-bound pairing credential",
    )

    assert features.version == "99.1.0"
    assert not features.foreground_control
    assert not features.owner_handshake
    assert not features.multi_target
    assert not features.target_mute
    assert not features.physical_source
    assert not features.virtual_source
    assert not features.keyring
    assert not features.provisional_commit
    assert not features.cancel_pairing
    assert not features.revoke_pairing
    assert not features.query_modes


def test_old_status_format_is_incompatible():
    result = decode_status({"ok": True, "state": "streaming", "device_ip": "192.0.2.10"})
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


def test_malformed_status_is_incompatible_without_echoing_backend_text():
    result = decode_status(b'{"streams": [')
    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible
    assert "streams" not in result.error.message


class _ProbeProcess:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[tuple[CommandSpec, float, bytes | None]] = []

    async def run(self, spec, timeout, stdin=None):
        self.calls.append((spec, timeout, stdin))
        return self.outcomes.pop(0)


def _output(text: str, *, exit_code: int = 0) -> Ok:
    return Ok(value=CommandOutput(exit_code=exit_code, stdout=text.encode(), stderr=b""))


def _streams(
    *, stdout: str = "", stderr: str = "", exit_code: int = 0,
) -> Ok:
    """Build a command result with an explicitly chosen stream per channel."""
    return Ok(value=CommandOutput(
        exit_code=exit_code, stdout=stdout.encode(), stderr=stderr.encode(),
    ))


# Go's flag package prints this before the usage block when a build has no
# ``--version`` flag, which is exactly what the pinned 0.5.0 binaries do.
_REJECTED_VERSION_FLAG = "flag provided but not defined: -version\n"


def _assert_pinned_public_surface(features: BackendFeatures) -> None:
    """Assert the recognized profile and the public capabilities it proves."""
    assert features.profile == "doubletake-0.5"
    assert features.version == "0.5.0"
    assert features.multi_target
    assert features.target_mute
    assert features.audio_probe
    # Public help proves nothing about application-private obligations.
    assert not features.foreground_control
    assert not features.owner_handshake
    assert not features.physical_source
    assert not features.virtual_source
    assert not features.audio_restart
    assert not features.target_bound_pairing
    assert not features.keyring
    assert not features.provisional_commit
    assert not features.cancel_pairing
    assert not features.revoke_pairing
    assert not features.query_modes


def test_compatibility_doc_pins_the_peeled_source_and_real_client_path():
    document = (Path(__file__).parents[2] / "docs" / "backend-compatibility.md").read_text()

    assert "e18f85d07f74a3b9d49f448762d28f3f7feb3938" in document
    assert "internal/daemon/daemon.go" in document
    assert "internal/daemon/daemonclient/client.go" in document
    assert "blob/c896e3689ab85c3ed520e502308dedfbb5a4c221/" not in document


def test_application_contract_fixture_is_explicitly_non_live_and_has_conformance_messages():
    contract = json.loads((FIXTURES / "contract-v1.json").read_text())

    assert contract["provenance"] == "application-contract-fixture"
    assert contract["live_support_proven"] is False
    assert contract["protocol_version"] == "v1"
    assert contract["published_source_commit"] == "e18f85d07f74a3b9d49f448762d28f3f7feb3938"
    assert contract["requests"]
    assert contract["replies"]
    assert contract["notices"]
    request_operations = {item["operation"] for item in contract["requests"]}
    assert {item["operation"] for item in contract["replies"]} == request_operations
    assert {item["kind"] for item in contract["notices"]} == {"status", "stream", "pairing"}
    assert request_operations >= {
        "status", "discover", "devices", "connect", "disconnect", "mute", "unmute", "query_modes",
        "start_audio", "restart_audio", "begin_pairing", "submit_pairing", "cancel_pairing",
        "prepare_pairing", "commit_pairing", "revoke_pairing", "mark_invalid",
        "shutdown", "volume", "audio_off",
    }
    assert contract["features"]["target_volume"] is False
    assert {item["operation"]: item["tag"] for item in contract["replies"] if item["operation"] in {"volume", "audio_off"}} == {
        "volume": "status_reply", "audio_off": "status_reply",
    }
    assert all("secret" not in json.dumps(item).lower() for item in contract["notices"])


def test_probe_is_read_only_and_does_not_send_stdin():
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    process = _ProbeProcess([_output(sender), _output(ctl, exit_code=2), _output("", exit_code=2)])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Ok)
    _assert_pinned_public_surface(result.value)
    assert all(stdin is None for _, _, stdin in process.calls)
    assert all(spec.argv[-1] in {"--help", "--version", "-capabilities"} for spec, _, _ in process.calls)


def test_probe_recognizes_the_pinned_surface_when_version_is_rejected():
    """The observed 0.5.0 sequence must yield the profile, not merely ``Ok``.

    The installed binaries write usage to stderr and leave stdout empty; they
    have no ``--version`` flag, so that probe exits 2 with Go's
    ``flag provided but not defined: -version`` banner followed by the usage
    block.  A probe that splices that rejected banner in front of the help text
    destroys the fingerprint's first line and silently reports an unknown
    backend, so the recognized profile and public capabilities are asserted
    here rather than the presence of a result object.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    process = _ProbeProcess([
        _streams(stderr=sender),
        _streams(stderr=ctl, exit_code=2),
        _streams(stderr="flag provided but not defined: -capabilities\n", exit_code=2),
        _streams(stderr=_REJECTED_VERSION_FLAG + sender, exit_code=2),
    ])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Ok)
    _assert_pinned_public_surface(result.value)
    assert result.value.supports("multi_target")
    assert result.value.supports("target_mute")
    assert result.value.supports("audio_probe")
    assert not result.value.supports("owner_handshake")
    assert [spec.argv for spec, _, _ in process.calls] == [
        ("doubletake", "--help"),
        ("doubletake-ctl", "--help"),
        ("doubletake", "-capabilities"),
        ("doubletake", "--version"),
    ]


def test_a_declared_version_still_recognizes_the_surface_it_ships_with():
    """A build that does answer ``--version`` must not gain a fake fingerprint.

    Version evidence is optional and separate: when the banner names the pinned
    release the surface is still fingerprinted from the usage block alone, and
    the declared version is reported without promoting any private capability.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    process = _ProbeProcess([
        _streams(stderr=sender),
        _streams(stderr=ctl, exit_code=2),
        _streams(stdout="doubletake 0.5.0\n", exit_code=0),
    ])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Ok)
    _assert_pinned_public_surface(result.value)


def test_probe_rejects_a_successful_contradictory_version_for_the_pinned_surface():
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    process = _ProbeProcess([
        _streams(stderr=sender),
        _streams(stderr=ctl, exit_code=2),
        _streams(stderr="flag provided but not defined: -capabilities\n", exit_code=2),
        _streams(stdout="doubletake version 9.9.9\n", exit_code=0),
    ])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


def test_a_usage_block_on_stderr_is_fingerprinted_despite_empty_stdout():
    """The blank-line hazard: an empty stdout must not precede the usage block.

    Go's flag package writes ``--help`` to stderr and nothing to stdout.  Joining
    the two streams puts an empty line before ``Usage of doubletake:``, so the
    first line stops being the usage header and the surface is never recognized.
    The same help text is therefore required to fingerprint identically whether
    it arrives on either stream, including when stdout carries a stray newline.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()

    def probe(sender_streams: dict, ctl_streams: dict) -> BackendFeatures:
        process = _ProbeProcess([
            _streams(**sender_streams),
            _streams(**ctl_streams, exit_code=2),
            _streams(stderr=_REJECTED_VERSION_FLAG + sender, exit_code=2),
        ])
        result = asyncio.run(probe_backend(process))
        assert isinstance(result, Ok), result
        return result.value

    on_stdout = probe({"stdout": sender}, {"stdout": ctl})
    on_stderr = probe({"stderr": sender}, {"stderr": ctl})
    blank_stdout = probe({"stdout": "\n", "stderr": sender}, {"stdout": "\n", "stderr": ctl})
    stray_stdout = probe(
        {"stdout": "deprecation: prefer -x11-window-id\n", "stderr": sender},
        {"stdout": "deprecation: prefer -x11-window-id\n", "stderr": ctl},
    )

    for features in (on_stdout, on_stderr, blank_stdout, stray_stdout):
        _assert_pinned_public_surface(features)


def test_version_evidence_is_reported_as_a_version_and_never_as_the_raw_banner():
    """A ``--version`` line is extracted, not spliced, and an error is not a version.

    ``--version`` output is optional evidence that arrives on its own stream.  It
    must be reduced to the version it declares: the banner text itself belongs
    nowhere in the decoded features, and Go's ``flag provided but not defined``
    rejection must contribute no version at all rather than being read as one.
    When the surface itself is recognized its own fingerprint names the version,
    so an unrecognized banner can never overwrite it.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    later_release = sender.replace(
        "  -bitrate int",
        "  -adaptive int\n    \tAdaptive mode\n  -bitrate int",
        1,
    )

    def probe(sender_help: str, version_stdout: str, version_stderr: str) -> BackendFeatures:
        process = _ProbeProcess([
            _streams(stderr=sender_help),
            _streams(stderr=ctl, exit_code=2),
            _streams(stderr="flag provided but not defined: -capabilities\n", exit_code=2),
            _streams(stdout=version_stdout, stderr=version_stderr),
        ])
        result = asyncio.run(probe_backend(process))
        assert isinstance(result, Ok), result
        return result.value

    declared = probe(later_release, "doubletake 9.9.9\n", "")
    on_stderr = probe(later_release, "", "doubletake 9.9.9\n")
    rejected = probe(later_release, "", _REJECTED_VERSION_FLAG)
    pinned_with_rejected = probe(sender, "", _REJECTED_VERSION_FLAG)

    assert declared.version == "9.9.9"
    assert on_stderr.version == "9.9.9"
    # Go's rejected-flag banner is not a version declaration.
    assert rejected.version == "unknown"
    assert pinned_with_rejected.version == "0.5.0"
    _assert_pinned_public_surface(pinned_with_rejected)
    for features in (declared, on_stderr, rejected):
        # Version evidence never promotes a capability on an unrecognized surface.
        assert features.profile == "doubletake-unknown"
        assert not features.multi_target
        assert not features.target_mute
        assert not features.audio_probe


def test_probe_still_fails_closed_on_an_unrecognized_help_surface():
    """Recognizing the pinned stderr capture must not weaken the fingerprint.

    A later release emits a perfectly valid Go usage block plus one new flag, and
    a foreign build emits prose that is not a Go usage block at all.  Both are
    served on the same stderr stream as the real capture and must still decode as
    the unknown profile with every capability off, including the public ones.
    """
    sender = (FIXTURES / "doubletake-0.5-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    later_release = sender.replace(
        "  -bitrate int",
        "  -adaptive int\n    \tAdaptive mode\n  -bitrate int",
        1,
    )
    assert later_release != sender

    for unknown_sender in (later_release, "Usage of doubletake:\n  not a flag row\n"):
        process = _ProbeProcess([
            _streams(stderr=unknown_sender),
            _streams(stderr=ctl, exit_code=2),
            _streams(stderr=_REJECTED_VERSION_FLAG + unknown_sender, exit_code=2),
        ])

        result = asyncio.run(probe_backend(process))

        assert isinstance(result, Ok), result
        assert result.value.profile == "doubletake-unknown"
        assert not result.value.multi_target
        assert not result.value.target_mute
        assert not result.value.audio_probe
        assert not result.value.supports("multi_target")
        assert not result.value.supports("audio_probe")


def test_probe_reports_missing_tool_as_a_fixed_dependency_diagnostic():
    missing = Err(error=type("D", (), {"code": ErrorCode.dependency_missing})())
    process = _ProbeProcess([missing])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_missing
    assert "doubletake" in result.error.message


def test_probe_reports_empty_help_as_incompatible():
    process = _ProbeProcess([_output(""), _output(""), _output("", exit_code=2)])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


# --- the vendored source-reporting surface ---------------------------------------
#
# The vendored patch (docs/backend-fork.md) adds ``-capabilities`` and reports the
# captured display in ``status``.  Recognition must require BOTH the patched help
# surface AND the machine-readable advertisement, must never flip a different gate,
# and must fail closed when either is missing.

_SOURCE_SENDER = (FIXTURES / "doubletake-0.5-source-help.txt").read_text()
_CTL = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
_ADVERTISEMENT = frozenset({"capabilities-v1", "status-source"})


def test_patched_surface_with_advertisement_reports_source_reporting_only():
    features = features_from_help(_SOURCE_SENDER, _CTL, advertised=_ADVERTISEMENT)

    assert features.profile == "doubletake-0.5+source"
    assert features.version == "0.5.0"
    assert features.source_reporting is True
    # Reporting which display was captured proves nothing about ownership, source
    # typing, audio or the credential service; those stay closed.
    assert features.physical_source is False
    assert features.foreground_control is False
    assert features.owner_handshake is False
    assert features.keyring is False
    assert features.virtual_source is False
    # The pinned release's own proven behaviours are unaffected.
    assert features.multi_target is True
    assert features.target_mute is True
    assert features.audio_probe is True


def test_patched_surface_without_advertisement_fails_closed():
    """An extra flag is not an advertisement."""

    features = features_from_help(_SOURCE_SENDER, _CTL)

    assert features.profile == "doubletake-unknown"
    assert features.source_reporting is False
    assert features.multi_target is False


def test_patched_surface_with_partial_advertisement_fails_closed():
    features = features_from_help(_SOURCE_SENDER, _CTL, advertised=frozenset({"capabilities-v1"}))

    assert features.profile == "doubletake-unknown"
    assert features.source_reporting is False


def test_advertisement_cannot_promote_an_unpatched_surface():
    """Tokens alone prove nothing: the help surface must match a known build."""

    features = features_from_help(
        (FIXTURES / "doubletake-0.5-help.txt").read_text(), _CTL, advertised=_ADVERTISEMENT
    )

    assert features.profile == "doubletake-0.5"
    assert features.source_reporting is False
    assert features.multi_target is True


def test_probe_reads_the_patched_advertisement_end_to_end():
    patched = (FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    process = _ProbeProcess([
        _streams(stderr=patched),
        _streams(stderr=_CTL, exit_code=2),
        _streams(stdout="capabilities-v1\nstatus-source\n"),
        _streams(stderr=_REJECTED_VERSION_FLAG + patched, exit_code=2),
    ])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Ok), result
    assert result.value.profile == "doubletake-0.5+source"
    assert result.value.source_reporting is True
    assert result.value.physical_source is False
    assert [spec.argv for spec, _, _ in process.calls] == [
        ("doubletake", "--help"),
        ("doubletake-ctl", "--help"),
        ("doubletake", "-capabilities"),
        ("doubletake", "--version"),
    ]


def test_probe_ignores_a_capability_banner_from_a_nonzero_exit():
    """A rejected flag prints a banner; that is not an advertisement."""

    patched = (FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    process = _ProbeProcess([
        _streams(stderr=patched),
        _streams(stderr=_CTL, exit_code=2),
        _streams(stdout="capabilities-v1\nstatus-source\n", exit_code=2),
        _streams(stderr=_REJECTED_VERSION_FLAG + patched, exit_code=2),
    ])

    result = asyncio.run(probe_backend(process))

    assert isinstance(result, Ok), result
    assert result.value.profile == "doubletake-unknown"
    assert result.value.source_reporting is False


@pytest.fixture
def composition_capability_cases():
    """Captured launch and inventory evidence; no process or desktop I/O."""
    class Launcher:
        def __init__(self, *, production_graph=True, available=True, ambient=None):
            self.production_graph = production_graph
            self._available = available
            self._ambient = ambient

        def available(self):
            return self._available

        def ambient_socket(self):
            return self._ambient

        def argv(self, socket_path):
            raise AssertionError("pure derivation must not build a launch")

    return SimpleNamespace(
        eligible=Launcher(), unavailable=Launcher(available=False),
        nonproduction=Launcher(production_graph=False),
        ambient=Launcher(ambient="/unowned/control.sock"),
        inventory=SimpleNamespace(physical_inventory_available=True),
        empty_inventory=SimpleNamespace(physical_inventory_available=False),
    )


def test_owned_control_is_composition_only(composition_capability_cases):
    from airplay_linux.backend.contract import CredentialProofVerdict
    from airplay_linux.runtime import derive_composition_capabilities

    cases = composition_capability_cases
    passed = CredentialProofVerdict(
        service_leg="passed", backend_positive_leg="passed",
        backend_negative_leg="passed", failure=None,
    )
    owned_tokens = frozenset({
        "capabilities-v1", "status-source", "status-source-complete",
        "owned_daemon_control", "foreground_control", "owner_handshake", "keyring",
    })
    for sender in ((FIXTURES / "doubletake-0.5-help.txt").read_text(), _SOURCE_SENDER):
        for tokens in (frozenset(), _ADVERTISEMENT, owned_tokens):
            decoded = features_from_help(sender, _CTL, advertised=tokens)
            assert decoded.owned_daemon_control is False
            assert decoded.source_reporting_complete is (
                sender == _SOURCE_SENDER and tokens == owned_tokens
            )
            assert decoded.foreground_control is False
            assert decoded.owner_handshake is False
            assert decoded.keyring is False

    process = _ProbeProcess([
        _streams(stderr=_SOURCE_SENDER), _streams(stderr=_CTL, exit_code=2),
        _streams(stdout="\n".join(owned_tokens)), _streams(stdout="doubletake 0.5.0\n"),
    ])
    raw = asyncio.run(probe_backend(process))
    assert isinstance(raw, Ok)
    assert raw.value.profile == "doubletake-0.5+source"
    assert raw.value.owned_daemon_control is False, "raw probe must never grant ownership"
    assert raw.value.source_reporting_complete is True
    assert raw.value.foreground_control is False
    assert raw.value.owner_handshake is False
    assert raw.value.keyring is False

    # Complete-source recognition is installed in Task 7. Its frozen output seam
    # can already exercise every pure composition conjunct here.
    complete = replace(raw.value, source_reporting_complete=True)
    derived = derive_composition_capabilities(
        complete, cases.eligible, passed, cases.inventory, None,
    )
    assert derived.owned_daemon_control is True
    assert derived.physical_source is True
    assert derived.keyring is True
    assert derived.foreground_control is False
    assert derived.owner_handshake is False
    assert raw.value.physical_source is False

    for launcher, ambient in (
        (cases.unavailable, None), (cases.nonproduction, None),
        (cases.ambient, cases.ambient.ambient_socket()),
    ):
        refused = derive_composition_capabilities(complete, launcher, passed, cases.inventory, ambient)
        assert refused.owned_daemon_control is False
        assert refused.physical_source is True
        assert refused.keyring is True

    for evidence, verifier in (
        (raw.value, cases.inventory), (complete, None), (complete, cases.empty_inventory),
    ):
        refused = derive_composition_capabilities(evidence, cases.eligible, passed, verifier, None)
        assert refused.physical_source is (verifier is cases.inventory)
        assert refused.owned_daemon_control is True


def test_composition_feature_defaults_require_exact_bools():
    raw = features_from_help(_SOURCE_SENDER, _CTL, advertised=_ADVERTISEMENT)
    for name in ("owned_daemon_control", "source_reporting_complete"):
        assert getattr(raw, name) is False
        assert raw.supports(name) is False
        assert replace(raw, **{name: True}).supports(name) is True
        for invalid in (0, 1, None, "true"):
            with pytest.raises(TypeError, match="must be a boolean"):
                replace(raw, **{name: invalid})


def test_credential_proof_requires_three_passed_legs_and_consistent_failure(composition_capability_cases):
    from airplay_linux.backend.contract import CredentialProofVerdict
    from airplay_linux.runtime import derive_composition_capabilities

    raw = features_from_help(_SOURCE_SENDER, _CTL, advertised=_ADVERTISEMENT)
    for legs in product(("passed", "failed", "not_run"), repeat=3):
        failure = ErrorCode.keyring_unavailable if "failed" in legs else None
        verdict = CredentialProofVerdict(
            service_leg=legs[0], backend_positive_leg=legs[1],
            backend_negative_leg=legs[2], failure=failure,
        )
        assert verdict.proven is (legs == ("passed", "passed", "passed"))
        result = derive_composition_capabilities(
            raw, composition_capability_cases.eligible, verdict, None, None,
        )
        assert result.keyring is verdict.proven
    for invalid in (True, 1, None, [], "unknown"):
        with pytest.raises((TypeError, ValueError), match="credential proof"):
            CredentialProofVerdict(
                service_leg=invalid, backend_positive_leg="not_run",
                backend_negative_leg="not_run", failure=None,
            )
    for legs, failure in (
        (("failed", "not_run", "not_run"), None),
        (("passed", "passed", "passed"), ErrorCode.keyring_unavailable),
        (("not_run", "not_run", "not_run"), "keyring_unavailable"),
    ):
        with pytest.raises((TypeError, ValueError), match="credential proof"):
            CredentialProofVerdict(
                service_leg=legs[0], backend_positive_leg=legs[1],
                backend_negative_leg=legs[2], failure=failure,
            )


def test_production_launcher_captures_eligibility_and_builds_only_private_argv(tmp_path, monkeypatch):
    import os

    from airplay_linux.process.launcher import ProductionLaunchCapability

    raw = features_from_help(_SOURCE_SENDER, _CTL, advertised=_ADVERTISEMENT)
    root = tmp_path / "r"
    root.mkdir(mode=0o700)
    launcher = ProductionLaunchCapability(raw, root, production_graph=True)
    assert launcher.available() is True
    assert launcher.ambient_socket() is None
    assert str(root) not in repr(launcher)

    def no_io(*args, **kwargs):
        raise AssertionError("captured launch capability performed filesystem I/O")

    monkeypatch.setattr(os, "open", no_io)
    monkeypatch.setattr(os, "stat", no_io)
    assert launcher.available() is True
    assert launcher.argv(str(root / "daemon.sock")) == (
        "doubletake", "-daemonize", "-socket", str(root / "daemon.sock"),
        "-cred-backend", "keyring",
    )
    for path in (
        "daemon.sock", str(tmp_path / "elsewhere.sock"), str(root),
        str(root / ".." / "escape.sock"), str(root) + "/./daemon.sock",
        str(root) + "//daemon.sock", str(root) + "/bad\0.sock", str(root / ("x" * 108)),
    ):
        with pytest.raises(ValueError, match="^invalid owned daemon socket path$"):
            launcher.argv(path)


def test_production_launcher_refuses_unproven_surface_root_or_origin(tmp_path):
    from airplay_linux.process.launcher import ProductionLaunchCapability

    raw = features_from_help(_SOURCE_SENDER, _CTL, advertised=_ADVERTISEMENT)
    root = tmp_path / "r"
    root.mkdir(mode=0o700)
    public = features_from_help((FIXTURES / "doubletake-0.5-help.txt").read_text(), _CTL)
    assert ProductionLaunchCapability(public, root, production_graph=True).available() is True
    for evidence, path, kwargs in (
        (features_from_help("-daemonize -socket -cred-backend", ""), root, {"production_graph": True}),
        (raw, root, {"production_graph": False}),
        (raw, root, {"production_graph": True, "ambient_socket": "/unowned/control.sock"}),
        (raw, Path("relative"), {"production_graph": True}),
        (raw, tmp_path / "missing", {"production_graph": True}),
    ):
        launcher = ProductionLaunchCapability(evidence, path, **kwargs)
        assert launcher.available() is False
    root.chmod(0o755)
    assert ProductionLaunchCapability(raw, root, production_graph=True).available() is False
    root.chmod(0o500)
    assert ProductionLaunchCapability(raw, root, production_graph=True).available() is False
    root.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(root, target_is_directory=True)
    assert ProductionLaunchCapability(raw, link, production_graph=True).available() is False
    child = root / "child"
    child.mkdir(mode=0o700)
    assert ProductionLaunchCapability(raw, link / "child", production_graph=True).available() is False


def test_connecting_status_decodes_the_published_unresolved_device_name():
    """The daemon emits an empty display name until the receiver resolves."""
    result = decode_status({
        "ok": True, "state": "connecting", "has_audio": False, "audio_muted": False,
        "streams": [{
            "device": "", "device_ip": "192.0.2.10", "state": "connecting",
            "has_audio": False, "audio_muted": False,
        }],
    })

    assert isinstance(result, StatusReply), result
    assert result.state == "connecting"
    assert result.device is None
    assert result.target is None
    assert result.streams[0].device == ""
    assert result.streams[0].target == "192.0.2.10"


def test_empty_device_name_is_still_refused_for_a_live_stream():
    result = decode_status({
        "ok": True, "state": "streaming", "has_audio": False, "audio_muted": False,
        "device": "", "device_ip": "192.0.2.10",
        "streams": [{
            "device": "", "device_ip": "192.0.2.10", "state": "streaming",
            "has_audio": False, "audio_muted": False,
        }],
    })

    assert isinstance(result, Err)
    assert result.error.code is ErrorCode.dependency_incompatible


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
    assert without_completeness.source_reporting is True


def test_target_resolution_requires_exact_rows_and_own_scope():
    sender, ctl, tokens = load_target_resolution_help()
    for row, replacement in (
        ("volume", "Set mirrored audio level for all streams"),
        ("audio", "Close mirrored audio for all streams"),
        ("disconnect", "Stop mirroring for all streams"),
    ):
        lines = ctl.splitlines()
        original = next(line for line in lines if line.startswith(f"  {row} "))
        changed = original.replace(
            "all streams, or only the given IP", replacement,
        )
        assert changed != original
        features = features_from_help(sender, ctl.replace(original, changed), advertised=tokens)
        assert features.profile == "doubletake-unknown"
        assert features.target_resolution is False
    unknown = features_from_help(sender, ctl, advertised=tokens | {"unexpected"})
    assert unknown.profile == "doubletake-unknown"
    assert unknown.target_resolution is False
    missing_base = features_from_help(sender, ctl, advertised=tokens - {"target-volume"})
    assert missing_base.profile == "doubletake-unknown"
    assert missing_base.target_resolution is False


def test_target_resolution_keeps_historical_profile_recognition():
    sender = (FIXTURES / "doubletake-0.5-source-help.txt").read_text()
    ctl = (FIXTURES / "doubletake-ctl-0.5-help.txt").read_text()
    old_tokens = frozenset({
        "capabilities-v1", "status-source", "target-resolution",
    })
    features = features_from_help(sender, ctl, advertised=old_tokens)
    assert features.profile == "doubletake-0.5+source"
    assert features.target_volume is False
    assert features.target_resolution is False


def test_target_resolution_feature_rejects_nonboolean_gate():
    sender, ctl, tokens = load_target_resolution_help()
    with pytest.raises(TypeError, match="backend capability target_resolution must be a boolean"):
        replace(features_from_help(sender, ctl, advertised=tokens), target_resolution=1)


def _resolution_status_document() -> dict:
    return json.loads((FIXTURES / "status-target-resolution-streaming.json").read_text())


def test_status_video_dimensions_decode_as_independent_optional_pairs():
    document = _resolution_status_document()
    decoded = decode_status(document)

    assert isinstance(decoded, StatusReply), decoded
    assert decoded.streams[0].effective_size == Size(width=1000, height=562)
    assert decoded.streams[0].video_size == Size(width=996, height=560)

    for field, invalid in (
        ("effective_width", 1001),
        ("effective_height", "562"),
        ("video_width", 995),
        ("video_height", None),
    ):
        malformed = _resolution_status_document()
        malformed["streams"][0][field] = invalid
        decoded = decode_status(malformed)
        assert isinstance(decoded, StatusReply), decoded
        stream = decoded.streams[0]
        if field.startswith("effective_"):
            assert stream.effective_size is None
            assert stream.video_size == Size(width=996, height=560)
        else:
            assert stream.effective_size == Size(width=1000, height=562)
            assert stream.video_size is None

    source_only = _resolution_status_document()
    source_only["streams"][0].pop("video_width")
    source_only["streams"][0].pop("video_height")
    source_only["streams"][0]["source"] = {
        "type": 1, "width": 1920, "height": 1080,
        "x": 0, "y": 0, "has_position": True,
    }
    decoded = decode_status(source_only)
    assert isinstance(decoded, StatusReply), decoded
    assert decoded.streams[0].video_size is None


def test_status_attempt_and_resolution_failures_are_typed():
    document = _resolution_status_document()
    document["resolution_failures"] = [{
        "target": "192.0.2.20",
        "attempt_id": "foreign-attempt",
        "code": "resolution_unsupported",
    }]

    document["streams"][0].pop("attempt_id")
    decoded = decode_status(document)
    assert isinstance(decoded, StatusReply), decoded
    assert decoded.streams[0].attempt_id is None
    assert decoded.resolution_failures[0].attempt_id == "foreign-attempt"

    for malformed in (
        None, True, 1, 1.5, [], {}, "", "contains space", "-leading", "é", "A" * 129,
    ):
        candidate = _resolution_status_document()
        candidate["streams"][0]["attempt_id"] = malformed
        decoded = decode_status(candidate)
        assert isinstance(decoded, StatusReply), decoded
        assert decoded.streams[0].attempt_id is None

    valid_wrong = _resolution_status_document()
    valid_wrong["streams"][0]["attempt_id"] = "wrong-valid-attempt"
    decoded = decode_status(valid_wrong)
    assert isinstance(decoded, StatusReply), decoded
    assert decoded.streams[0].attempt_id == "wrong-valid-attempt"

    for malformed in (None, True, 1, "contains space", "-leading", "é", "A" * 129):
        candidate = _resolution_status_document()
        candidate["resolution_failures"] = [{
            "target": "192.0.2.10", "attempt_id": malformed,
            "code": "resolution_unsupported",
        }]
        rejected = decode_status(candidate)
        assert isinstance(rejected, Err)
        assert rejected.error.code is ErrorCode.dependency_incompatible

    duplicate = _resolution_status_document()
    duplicate["resolution_failures"] = [
        {"target": "192.0.2.10", "attempt_id": "A", "code": "resolution_unsupported"},
        {"target": "192.0.2.10", "attempt_id": "A", "code": "resolution_unsupported"},
    ]
    rejected = decode_status(duplicate)
    assert isinstance(rejected, Err)
    assert rejected.error.code is ErrorCode.dependency_incompatible


def test_resolution_status_preserves_legacy_aggregate_projection():
    document = _resolution_status_document()
    document["streams"].append({
        "device": "Other TV", "device_ip": "192.0.2.20", "state": "streaming",
        "has_audio": True, "audio_muted": True, "attempt_id": "foreign-attempt",
        "effective_width": 1280, "effective_height": 720,
        "video_width": 1280, "video_height": 720,
    })
    document["resolution_failures"] = [{
        "target": "192.0.2.30", "attempt_id": "failed-attempt",
        "code": "resolution_unsupported",
    }]

    decoded = decode_status(document)

    assert isinstance(decoded, StatusReply), decoded
    assert decoded.state == "streaming"
    assert decoded.device == "TV"
    assert decoded.target == "192.0.2.10"
    assert decoded.has_audio is False
    assert decoded.audio_muted is False
    assert decoded.streams[1].attempt_id == "foreign-attempt"
    assert decoded.resolution_failures[0].target == "192.0.2.30"


def test_attempt_disconnect_decoder_rejects_timeout_without_outcome():
    value = {
        "ok": True, "state": "streaming", "has_audio": False,
        "audio_muted": False, "target": "192.0.2.10",
        "attempt_id": "00000000-0000-4000-8000-000000000001",
        "disconnect_outcome": "already_retired",
    }
    decoded = backend_contract.decode_disconnect(
        value, target="192.0.2.10",
        attempt_id="00000000-0000-4000-8000-000000000001",
    )
    assert isinstance(decoded, DisconnectReply), decoded
    assert decoded.outcome == "already_retired"

    rejected = backend_contract.decode_disconnect(
        {
            "ok": False, "state": "streaming", "has_audio": False,
            "audio_muted": False, "target": "192.0.2.10",
            "attempt_id": "00000000-0000-4000-8000-000000000001",
            "code": "cleanup_timeout", "error": "cleanup_timeout",
        },
        target="192.0.2.10",
        attempt_id="00000000-0000-4000-8000-000000000001",
    )
    assert isinstance(rejected, Err)
    assert rejected.error.code is ErrorCode.dependency_incompatible


def test_backend_stream_constructor_validates_even_video_size_without_tightening_size():
    valid = BackendStream(
        device="TV", target="192.0.2.10", state="streaming",
        has_audio=False, audio_muted=False,
        video_size=Size(width=2, height=16384),
    )
    assert valid.video_size == Size(width=2, height=16384)
    assert Size(width=3, height=1079) == Size(width=3, height=1079)

    for invalid in (
        Size(width=1, height=2),
        Size(width=3, height=1080),
        Size(width=1920, height=1079),
    ):
        with pytest.raises(ValueError):
            BackendStream(
                device="TV", target="192.0.2.10", state="streaming",
                has_audio=False, audio_muted=False, video_size=invalid,
            )

    with pytest.raises(TypeError):
        BackendStream(
            device="TV", target="192.0.2.10", state="streaming",
            has_audio=False, audio_muted=False, video_size=object(),
        )


def test_resolution_failure_constructor_requires_exact_closed_code():
    failure = backend_contract.ResolutionFailure(
        target="192.0.2.10", attempt_id="00000000-0000-4000-8000-000000000001",
        code="resolution_unsupported",
    )
    assert failure.code == "resolution_unsupported"

    class ResolutionCode(str):
        pass

    with pytest.raises(TypeError):
        backend_contract.ResolutionFailure(
            target="192.0.2.10", attempt_id="00000000-0000-4000-8000-000000000001",
            code=ResolutionCode("resolution_unsupported"),
        )
    with pytest.raises(ValueError):
        backend_contract.ResolutionFailure(
            target="192.0.2.10", attempt_id="00000000-0000-4000-8000-000000000001",
            code="other",
        )
