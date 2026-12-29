from __future__ import annotations

import importlib.util
import os
import re
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory


_PATCH_DIRECTORY = Path("vendor/doubletake")
_PACKAGES = (
    "internal/airplay",
    "internal/daemon",
    "cmd/doubletake-ctl",
    "internal/daemon/daemonclient",
)
_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def extract_go_declaration(source: str, prefix: str) -> str:
    lines = source.splitlines()
    starts = [index for index, line in enumerate(lines) if line.startswith(prefix)]
    if len(starts) != 1:
        raise AssertionError(f"expected one complete declaration: {prefix}")
    start = starts[0]
    if lines[start].startswith("var ") or lines[start].endswith("}"):
        end = start
    else:
        end = next((index for index in range(start + 1, len(lines)) if lines[index] == "}"), None)
        if end is None:
            raise AssertionError(f"missing closing declaration boundary: {prefix}")
    return "\n".join(lines[start : end + 1])


def _patch_postimages(source_root: Path) -> dict[str, str]:
    patch_path = source_root / _PATCH_DIRECTORY / "0004-target-volume.patch"
    sections: dict[str, list[str]] = {}
    current: str | None = None
    for line in patch_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("+++ b/"):
            current = line.removeprefix("+++ b/")
            sections[current] = []
        elif line.startswith("diff --git "):
            current = None
        elif current is not None and line[:1] in ("+", " "):
            sections[current].append(line[1:])
    return {path: "\n".join(lines) + "\n" for path, lines in sections.items()}


def _apply_resolution_patch(sources: dict[str, str], patch_text: str) -> dict[str, str]:
    result = dict(sources)
    patch_lines = patch_text.splitlines()
    index = 0
    while index < len(patch_lines):
        line = patch_lines[index]
        if not line.startswith("diff --git "):
            index += 1
            continue
        index += 1
        while index < len(patch_lines) and not patch_lines[index].startswith("--- "):
            index += 1
        if index >= len(patch_lines):
            raise AssertionError("patch file section is missing its old path")
        old_path = patch_lines[index].removeprefix("--- ")
        index += 1
        if index >= len(patch_lines) or not patch_lines[index].startswith("+++ "):
            raise AssertionError("patch file section is missing its new path")
        new_path = patch_lines[index].removeprefix("+++ ")
        if new_path == "/dev/null":
            raise AssertionError("deletion-only patch files are not supported")
        path = new_path.removeprefix("b/")
        if old_path == "/dev/null":
            original: list[str] = []
        else:
            old_relative = old_path.removeprefix("a/")
            if old_relative != path:
                raise AssertionError(f"renamed patch path is unsupported: {old_relative} -> {path}")
            if path not in result:
                raise AssertionError(f"patch input is missing its 0004 postimage: {path}")
            original = result[path].splitlines()
        output: list[str] = []
        old_cursor = 0
        index += 1
        while index < len(patch_lines) and not patch_lines[index].startswith("diff --git "):
            header = _HUNK_HEADER.match(patch_lines[index])
            if header is None:
                index += 1
                continue
            old_start = int(header.group(1))
            hunk_old_start = max(old_start - 1, 0)
            if hunk_old_start < old_cursor:
                raise AssertionError(f"overlapping or unordered hunk in {path}")
            output.extend(original[old_cursor:hunk_old_start])
            old_cursor = hunk_old_start
            index += 1
            while index < len(patch_lines) and not patch_lines[index].startswith(("@@ ", "diff --git ")):
                hunk_line = patch_lines[index]
                if hunk_line == r"\ No newline at end of file":
                    index += 1
                    continue
                if not hunk_line or hunk_line[0] not in " +-":
                    break
                value = hunk_line[1:]
                if hunk_line[0] in " -":
                    if old_cursor >= len(original) or original[old_cursor] != value:
                        actual = original[old_cursor] if old_cursor < len(original) else "<eof>"
                        raise AssertionError(
                            f"0005 context mismatch in {path} at line {old_cursor + 1}: "
                            f"expected {value!r}, found {actual!r}"
                        )
                    if hunk_line[0] == " ":
                        output.append(value)
                    old_cursor += 1
                elif hunk_line[0] == "+":
                    output.append(value)
                index += 1
        output.extend(original[old_cursor:])
        result[path] = "\n".join(output) + "\n"
    return result


def _resolution_postimages(*, source_root: Path) -> dict[str, str]:
    resolved_root = source_root.resolve(strict=True)
    sources = _patch_postimages(resolved_root)
    patch_path = resolved_root / _PATCH_DIRECTORY / "0005-target-resolution.patch"
    if not patch_path.is_file():
        raise FileNotFoundError(f"missing carried target-resolution patch: {patch_path}")
    return _apply_resolution_patch(sources, patch_path.read_text(encoding="utf-8"))


def resolution_proof_files(sources: dict[str, str], *, source_root: Path) -> dict[str, str]:
    resolved_root = source_root.resolve(strict=True)
    support_path = resolved_root / "tests" / "backend" / "test_carried_source_patch.py"
    support_name = f"carried_source_support_{hash(str(resolved_root)) & 0xFFFFFFFFFFFFFFFF:x}"
    support_spec = importlib.util.spec_from_file_location(support_name, support_path)
    if support_spec is None or support_spec.loader is None:
        raise ImportError(f"could not load carried proof support from {support_path}")
    support_module = importlib.util.module_from_spec(support_spec)
    support_spec.loader.exec_module(support_module)
    volume_airplay_tests = support_module._VOLUME_AIRPLAY_TESTS
    volume_proof_files = support_module._volume_proof_files

    files = volume_proof_files(sources)
    resolution_declarations = "\n\n".join(
        extract_go_declaration(sources["internal/airplay/resolution.go"], prefix)
        for prefix in (
            "type VideoSize struct",
            "var ErrResolutionUnsupported =",
            "func ValidateVideoSize(",
            "func validateCandidateVideoSize(",
            "func checkedMulInt64(",
            "func copyVideoSize(",
            "func FitVideoSize(",
        )
    )
    airplay_source = files["internal/airplay/carried.go"]
    files["internal/airplay/carried.go"] = airplay_source.rstrip() + "\n\n" + resolution_declarations + "\n"
    airplay_methods = "\n\n".join(
        extract_go_declaration(sources["internal/airplay/mirror.go"], prefix)
        for prefix in (
            "func (s *MirrorSession) EncodedVideoSize(",
            "func (s *MirrorSession) recordEncodedVideoSize(",
            "func (s *MirrorSession) EffectiveVideoSize(",
        )
    )
    files["internal/airplay/carried.go"] = files["internal/airplay/carried.go"].rstrip() + "\n\n" + airplay_methods + "\n"
    boundary_path = "internal/airplay/boundary.go"
    boundary = files[boundary_path]
    old_session = "type MirrorSession struct { client *AirPlayClient; sessionURI string; noAudio bool; audioStream *AudioStream; initialVolume *int; initialVolumeState string }"
    new_session = "type MirrorSession struct { client *AirPlayClient; sessionURI string; noAudio bool; audioStream *AudioStream; initialVolume *int; initialVolumeState string; videoWidth, videoHeight int; videoSizeMu sync.RWMutex; effectiveSize VideoSize; maxResolution *VideoSize }"
    assert boundary.count(old_session) == 1
    boundary = boundary.replace(old_session, new_session)
    boundary += "\nfunc ProofSizedSession(effective, maximum VideoSize, width, height int) (*MirrorSession, error) {\n\tsession := &MirrorSession{effectiveSize: effective, maxResolution: copyVideoSize(&maximum)}\n\tif err := session.recordEncodedVideoSize(width, height); err != nil { return nil, err }\n\treturn session, nil\n}\n"
    boundary = boundary.replace('type VideoCodec string', 'type VideoCodec string\nconst VideoCodecH264 VideoCodec = "h264"\nconst VideoCodecHEVC VideoCodec = "hevc"')
    files[boundary_path] = boundary
    setup_tests = sources["internal/airplay/mirror_setup_test.go"]
    fit_test = extract_go_declaration(setup_tests, "func TestFitVideoSize(")
    files["internal/airplay/carried_test.go"] = volume_airplay_tests.rstrip() + "\n\n" + fit_test + "\n"
    daemon_source = files["internal/daemon/carried.go"].replace('"fmt";', '"fmt"; "io"; "log";')
    resolution_source = sources["internal/daemon/resolution.go"]
    resolution_declarations = resolution_source[resolution_source.index("type DisconnectOutcome"):]
    files["internal/daemon/carried.go"] = daemon_source.rstrip() + "\n\n" + resolution_declarations.rstrip() + "\n"
    daemon_boundary = files["internal/daemon/boundary.go"]
    daemon_boundary = daemon_boundary.replace('import ("context"; "doubletake/internal/airplay")', 'import ("context"; "fmt"; "time"; "doubletake/internal/airplay")')
    daemon_boundary = daemon_boundary.replace('// Connection establishment is an external boundary; no networking or discovery.\nfunc (d *Daemon) connectAndStream(ctx context.Context, entry *activeStream, target string, port int, pin string) { <-ctx.Done() }\n', '')
    daemon_boundary += '''
var ProofGroupKeys []videoCaptureKey
var ProofGroupErrorCodec airplay.VideoCodec
var ProofOnCapture func(int,int,airplay.VideoCodec)
func (d *Daemon) prepareVideoCapture(context.Context, string, string, ...airplay.VideoCodec) (*airplay.CapturePreparation, error) { return &airplay.CapturePreparation{}, nil }
func (d *Daemon) getOrStartPreparedCaptureGroup(_ context.Context, entry *activeStream, _ *airplay.CapturePreparation, width, height int, codec airplay.VideoCodec) (*airplay.BroadcastCapture, time.Duration, error) {
    if ProofOnCapture != nil { ProofOnCapture(width,height,codec) }
    if codec == ProofGroupErrorCodec { return nil,0,fmt.Errorf("%w: injected HEVC refusal",airplay.ErrAutomaticVideoCodecUnavailable) }
    key := normalizedVideoCaptureKey(width,height,codec)
    d.mu.Lock()
    group := d.captureGroups[key]
    if group == nil {
        group = &videoCaptureGroup{key:key,broadcast:&airplay.BroadcastCapture{}}
        d.captureGroups[key] = group
        ProofGroupKeys = append(ProofGroupKeys,key)
    }
    entry.captureGroup = group
    broadcast := group.broadcast
    lead := group.minimumVideoLead
    d.mu.Unlock()
    return broadcast,lead,nil
}
'''
    files["internal/daemon/boundary.go"] = daemon_boundary
    production_daemon = sources["internal/daemon/daemon.go"]
    production_declarations = "\n\n".join(
        extract_go_declaration(production_daemon, prefix)
        for prefix in (
            "func (d *Daemon) connectAndStream(",
            "func retryMirrorSetupAfterDigestChallenge(",
            "func normalizedVideoCaptureKey(",
            "func requiredPairingCredentialKind(",
            "func restoreSavedPairing(",
            "func (d *Daemon) mirrorStreamConfig(",
            "func (d *Daemon) finishCaptureGroup(",
            "func (d *Daemon) detachCaptureGroupStreamsLocked(",
        )
    )
    files["internal/daemon/carried.go"] = files["internal/daemon/carried.go"].rstrip() + "\n\n" + production_declarations + "\n"
    airplay_boundary_path = "internal/airplay/boundary.go"
    airplay_boundary = files[airplay_boundary_path]
    airplay_boundary = airplay_boundary.replace(
        "type AirPlayClient struct { conn net.Conn; mu sync.Mutex; cseq atomic.Int64; encrypted bool; encReadKey []byte; encReadNonce uint64; authPassword string; authChallenge *digestChallenge }",
        "type AirPlayClient struct { conn net.Conn; mu sync.Mutex; cseq atomic.Int64; encrypted bool; encReadKey []byte; encReadNonce uint64; authPassword string; authChallenge *digestChallenge; PairKeys *PairingKeys; PairingID string }",
    )
    airplay_boundary += '''
type PairingKeys struct { SharedSecret, Ed25519Public, Ed25519Private []byte }
type SavedCredentials struct { RestoreToken string; PairingID string; PairKeys *PairingKeys }
func (*CredentialStore) Lookup(string) *SavedCredentials { return nil }
func (*CredentialStore) SavePairing(string,string,[]byte,[]byte,string) error { return nil }
func (*SavedCredentials) HasPairingCredentials() bool { return false }
func (*AirPlayClient) RestorePairingCredentials(*SavedCredentials) error { return nil }
func (*AirPlayClient) Connect(context.Context) error { return nil }
func (*AirPlayClient) SetPassword(string) {}
func (*AirPlayClient) GetInfo() (*ReceiverInfo, error) { return &ReceiverInfo{Name:"TV",DeviceID:"device"},nil }
func (*AirPlayClient) Pair(context.Context,string) error { return nil }
func (*AirPlayClient) PairVerify(context.Context) error { return nil }
func (*AirPlayClient) FairPlaySetup(context.Context) error { return nil }
func (*AirPlayClient) StartPINDisplay() error { return nil }
func (*AirPlayClient) PairingProtocol() string { return "proof" }
var ProofSetup func(StreamConfig,func(int,int,VideoCodec)(VideoPreparationResult,error)) (*MirrorSession,error)
func (*AirPlayClient) SetupMirrorWithCalibratedVideoPreparation(_ context.Context, cfg StreamConfig, prepare func(int,int,VideoCodec)(VideoPreparationResult,error)) (*MirrorSession,error) {
    if ProofSetup != nil { return ProofSetup(cfg,prepare) }
    return ProofSession(nil,"unrequested",nil),nil
}
type VideoPreparationResult struct { MinimumVideoLead time.Duration }
func NewAirPlayClient(string,int) *AirPlayClient { return &AirPlayClient{} }
func NewAirPlayClientForDevice(AirPlayDevice) *AirPlayClient { return &AirPlayClient{} }
type ReceiverInfo struct { Name, Model, DeviceID string; RequiresPasswordFlag bool; CredentialKind PairingCredential }
func (info *ReceiverInfo) RequiresPassword() bool { return info.RequiresPasswordFlag }
func (info *ReceiverInfo) RequiredPairingCredential() PairingCredential { return info.CredentialKind }
type PairingCredential uint8
const PairingCredentialPassword PairingCredential = 1
const PairingCredentialPIN PairingCredential = 2
const PairingCredentialNone PairingCredential = 0
var ErrFairPlayUnsupported = errors.New("FairPlay unsupported")
var ErrAutomaticVideoCodecUnavailable = errors.New("automatic codec unavailable")
const VideoCodecAuto VideoCodec = "auto"
func (*MirrorSession) StreamFrames(context.Context,*ScreenCapture,time.Duration) error { return nil }
type CapturePreparation struct {}
func (*CapturePreparation) Close() {}
func (*CapturePreparation) AutomaticHEVCAvailable() bool { return true }
func (*CapturePreparation) MeasuredVideoLatency() time.Duration { return 0 }
'''
    files[airplay_boundary_path] = airplay_boundary
    resolution_test_source = sources["internal/daemon/resolution_test.go"]
    resolution_tests = "\n\n".join(
        extract_go_declaration(resolution_test_source, prefix)
        for prefix in (
            "func TestDecodeResolutionRequestStrict(",
            "func resolutionTestDaemon(",
            "func resolutionTestEntry(",
            "func TestDisconnectAttemptActiveAndDetachedFailure(",
            "func TestDisconnectAttemptLostReplyThenNewerAttempt(",
            "func TestDisconnectUnknownAttemptDoesNotMutate(",
            "func TestDisconnectAttemptJoinsInProgressCleanup(",
            "func TestResolutionCompletionEvidenceLifetime(",
            "func TestResolutionFailurePublishedAfterCleanup(",
            "func TestResolutionStatusEnvelopes(",
            "type proofVideoCandidate struct",
            "type proofSetupResult struct",
            "func runProductionConnectAndStream(",
            "func TestResolutionSnapshotAndCredentialResume(",
            "func TestResolutionFitAfterRefreshFallbackAndDigestRetry(",
            "func TestResolutionCaptureGroupsAndEncodedSize(",
            "func TestDisconnectOutcomeSerializerEnvelopes(",
            "func TestDisconnectAttemptTimeoutRetainsOwner(",
        )
    )
    files["internal/daemon/carried_test.go"] = files["internal/daemon/carried_test.go"].rstrip() + "\n\n" + resolution_tests + "\n"
    wrappers = sources["internal/daemon/daemonclient/client.go"]
    wrapper_declarations = "\n\n".join(
        extract_go_declaration(wrappers, prefix)
        for prefix in (
            "func (c *Client) ConnectWithOptions(",
            "func (c *Client) DisconnectAttempt(",
            "func copyBool(",
            "func copyInt(",
            "func copyVideoSize(",
        )
    )
    client_source = files["internal/daemon/daemonclient/carried.go"]
    client_source = client_source.replace('import "doubletake/internal/daemon"', 'import ("doubletake/internal/airplay"; "doubletake/internal/daemon")')
    files["internal/daemon/daemonclient/carried.go"] = client_source.rstrip() + "\n\n" + wrapper_declarations + "\n"
    client_test = extract_go_declaration(
        sources["internal/daemon/daemonclient/resolution_test.go"],
        "func TestResolutionClientRequestEnvelopes(",
    )
    client_tests = files["internal/daemon/daemonclient/carried_test.go"]
    client_tests = client_tests.replace('import ("bytes"; "testing")', 'import ("bytes"; "fmt"; "testing"; "doubletake/internal/airplay")')
    files["internal/daemon/daemonclient/carried_test.go"] = client_tests.rstrip() + "\n\n" + client_test + "\n"
    cli_test = extract_go_declaration(
        sources["cmd/doubletake-ctl/resolution_test.go"],
        "func TestParseResolutionConnectAndDisconnect(",
    )
    cli_tests = files["cmd/doubletake-ctl/carried_test.go"]
    cli_tests = cli_tests.replace('"testing")', '"fmt"; "testing"; "doubletake/internal/airplay")')
    files["cmd/doubletake-ctl/carried_test.go"] = cli_tests.rstrip() + "\n\n" + cli_test + "\n"
    return files


def materialize_carried_resolution_proof(destination: Path, *, source_root: Path) -> Path:
    resolved_root = source_root.resolve(strict=True)
    destination = destination.resolve()
    if (
        destination == resolved_root
        or resolved_root in destination.parents
        or destination in resolved_root.parents
    ):
        raise ValueError("proof destination must be separate from the persistent source root")
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    files = resolution_proof_files(_resolution_postimages(source_root=resolved_root), source_root=resolved_root)
    for relative, content in files.items():
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    marker = destination / "source-root.txt"
    marker.write_text(str(resolved_root) + "\n", encoding="utf-8")
    return destination


def _execute_proof(proof_root: Path) -> tuple[dict[str, object], ...]:
    go = shutil.which("go")
    if go is None:
        raise RuntimeError(
            "Go toolchain is required for the executable carried target-resolution producer proof. "
            "Install Go 1.22 or newer and ensure `go` is on PATH, then rerun this test."
        )
    selected_package = os.environ.get("AIRPLAY_RESOLUTION_GO_PACKAGE")
    selected_case = os.environ.get("AIRPLAY_RESOLUTION_GO_CASE")
    if (selected_package is None) != (selected_case is None):
        raise AssertionError("Go proof package and case selectors must be supplied together")
    outputs: list[str] = []
    for package in _PACKAGES:
        command = [go, "test", "-count=1", "-v"]
        if selected_package is not None:
            command += ["-run", selected_case if package == selected_package else "^$"]
        command.append(".")
        result = subprocess.run(
            command,
            cwd=proof_root / package,
            env={
                **os.environ,
                "CGO_ENABLED": "0",
                "GOPROXY": "off",
                "GOSUMDB": "off",
                "GOTOOLCHAIN": "local",
                "GOWORK": "off",
                "GOFLAGS": "",
            },
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if result.returncode != 0:
            raise AssertionError(f"{package}:\n{result.stdout}{result.stderr}")
        outputs.append(result.stdout)
    import json

    traces = tuple(
        json.loads(line.removeprefix("TRACE_JSON="))
        for output in outputs
        for line in output.splitlines()
        if line.startswith("TRACE_JSON=")
    )
    if not traces:
        raise AssertionError("carried target-resolution proof emitted no traces")
    return traces


def carried_target_resolution_traces(
    proof_root: Path | None = None,
    *,
    source_root: Path | None = None,
) -> tuple[dict[str, object], ...]:
    if proof_root is not None:
        if source_root is None:
            raise ValueError("an explicit persistent source_root is required with proof_root")
        resolved_source_root = source_root.resolve(strict=True)
        resolved_proof_root = proof_root.resolve(strict=True)
        marker = resolved_proof_root / "source-root.txt"
        if not marker.is_file() or marker.read_text(encoding="utf-8").strip() != str(resolved_source_root):
            raise ValueError("proof tree source-root.txt does not match source_root")
        return _execute_proof(resolved_proof_root)

    if source_root is None:
        resolved_source_root = Path(__file__).resolve().parents[2]
    else:
        resolved_source_root = source_root.resolve(strict=True)
    with TemporaryDirectory(prefix="av-resolution-") as directory:
        root = materialize_carried_resolution_proof(Path(directory) / "proof", source_root=resolved_source_root)
        return _execute_proof(root)
