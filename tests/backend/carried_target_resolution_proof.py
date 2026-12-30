from __future__ import annotations

import importlib.util
import json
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
        if not patch_lines[index].startswith("diff --git "):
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
                # Files first touched by 0005 carry a single whole-file hunk.
                header = _HUNK_HEADER.match(patch_lines[index + 1])
                if header is None or int(header.group(1)) != 1:
                    raise AssertionError(f"missing complete upstream context for {path}")
                old_count = int(header.group(2) or 1)
                old_lines = []
                for context_line in patch_lines[index + 2 :]:
                    if context_line.startswith(("diff --git ", "@@ ")):
                        break
                    if context_line.startswith((" ", "-")):
                        old_lines.append(context_line[1:])
                if len(old_lines) != old_count:
                    raise AssertionError(f"incomplete upstream context for {path}")
                result[path] = "\n".join(old_lines) + "\n"
            original = result[path].splitlines()
        output: list[str] = []
        old_cursor = 0
        index += 1
        while index < len(patch_lines) and not patch_lines[index].startswith("diff --git "):
            header = _HUNK_HEADER.match(patch_lines[index])
            if header is None:
                index += 1
                continue
            hunk_old_start = max(int(header.group(1)) - 1, 0)
            if hunk_old_start < old_cursor:
                raise AssertionError(f"overlapping or unordered hunk in {path}")
            output.extend(original[old_cursor:hunk_old_start])
            old_cursor = hunk_old_start
            expected_old = int(header.group(2) or 1)
            expected_new = int(header.group(4) or 1)
            seen_old = seen_new = 0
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
                    old_cursor += 1
                    seen_old += 1
                if hunk_line[0] in " +":
                    output.append(value)
                    seen_new += 1
                index += 1
            if (seen_old, seen_new) != (expected_old, expected_new):
                raise AssertionError(f"incorrect hunk counts in {path}")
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
    support_path = resolved_root / "tests/backend/test_carried_source_patch.py"
    support_spec = importlib.util.spec_from_file_location("carried_source_support", support_path)
    if support_spec is None or support_spec.loader is None:
        raise ImportError(f"could not load carried proof support from {support_path}")
    support = importlib.util.module_from_spec(support_spec)
    support_spec.loader.exec_module(support)
    files = support._volume_proof_files(sources)
    client = sources["internal/airplay/client.go"]
    mirror = sources["internal/airplay/mirror.go"]
    daemon = sources["internal/daemon/daemon.go"]

    airplay_code = files.pop("internal/airplay/carried.go")
    mirror_support_prefixes = (
        "func audioVolumeBody(", "func copyAudioIntent(", "func (c *AirPlayClient) setupAudioLevel(",
        "func (s *MirrorSession) InitialAudioLevel(", "func (s *MirrorSession) SetAudioLevel(",
        "func (s *MirrorSession) SetAudioMuted(", "func (s *MirrorSession) HasAudio(",
        "func (s *MirrorSession) AudioStream(",
    )
    for prefix in mirror_support_prefixes:
        declaration = extract_go_declaration(mirror, prefix)
        assert airplay_code.count(declaration) == 1, prefix
        airplay_code = airplay_code.replace(declaration + "\n", "")
    airplay_code = airplay_code.replace('"math"; ', "")
    files["internal/airplay/client.go"] = airplay_code + "\n" + "\n\n".join(
        extract_go_declaration(client, prefix)
        for prefix in (
            "func (c *AirPlayClient) SetupMirror(",
            "func (c *AirPlayClient) SetupMirrorWithVideoPreparation(",
            "type VideoPreparationResult struct",
            "func (c *AirPlayClient) SetupMirrorWithVideoCodecPreparation(",
            "func (c *AirPlayClient) SetupMirrorWithCalibratedVideoPreparation(",
            "type DisplayInfo struct",
            "type DisplayHDRInfo struct",
            "func (i *ReceiverInfo) DisplaySize(",
            "func (i *ReceiverInfo) MirrorSize(",
            "func (i *ReceiverInfo) MaxVideoSize(",
        )
    ) + "\n"
    mirror_prefixes = mirror_support_prefixes + (
        "type MirrorSession struct", "type mirrorSetupRequest struct",
        "func (r mirrorSetupRequest) sessionPlist(", "func (r mirrorSetupRequest) controlPlist(",
        "func (r mirrorSetupRequest) legacyStreamPlist(", "func streamOnlyPlist(",
        "func clonePlistMap(", "func setupShapeRejected(", "func setupOrderRejected(",
        "func audioLayoutName(", "func (c *AirPlayClient) setupMirrorSession(",
        "func addModernScreenAudioStreamFields(", "func addScreenAudioStreamFields(",
        "func addFairPlayRootFields(", "func (s *MirrorSession) EncodedVideoSize(",
        "func (s *MirrorSession) recordEncodedVideoSize(", "func (s *MirrorSession) clearEncodedVideoSize(", "func (s *MirrorSession) EffectiveVideoSize(",
        "func (s *MirrorSession) failStream(", "func (s *MirrorSession) streamFailure(",
        "func (s *MirrorSession) stopCaptureOnStreamFailure(", "func (s *MirrorSession) StreamFrames(",
        "func codecConfigNeedsSend(", "func min(", "type h264Parser struct",
        "func newH264Parser(", "func (p *h264Parser) Push(", "func (p *h264Parser) pushAnnexB(",
        "func (p *h264Parser) pushAVCC(", "func hasStartCode(", "func findStartCode(",
        "func splitAnnexBAccessUnit(", "func stripStartCode(", "func avccWrap(",
        "type h264BitReader struct", "func (r *h264BitReader) readBit(",
        "func (r *h264BitReader) readBits(", "func (r *h264BitReader) readUE(",
        "func (r *h264BitReader) readSE(", "func stripEmulationPrevention(", "func spsDimensions(",
        "func buildAVCCConfig(", "func nalType(", "func isFirstSlice(",
        "func (s *MirrorSession) sendCodecFrame(", "func (s *MirrorSession) sendFrame(",
        "func putFloat32LE(", "func plistInt(", "func plistStreamPorts(",
        "func (s *MirrorSession) startWorker(", "func (s *MirrorSession) Close(",
    )
    files["internal/airplay/mirror.go"] = (
        'package airplay\nimport ("bytes"; "context"; "crypto/cipher"; "crypto/rand"; '
        '"encoding/binary"; "errors"; "fmt"; "io"; "log"; "math"; "net"; "strconv"; '
        '"strings"; "sync"; "time")\n'
        + "\n\n".join(extract_go_declaration(mirror, prefix) for prefix in mirror_prefixes) + "\n"
    )
    for name in ("resolution.go", "video_codec.go", "mirror_hevc.go"):
        files[f"internal/airplay/{name}"] = sources[f"internal/airplay/{name}"]
    boundary = support._VOLUME_AIRPLAY_BOUNDARY
    boundary = boundary.replace("type VideoCodec string\n", "")
    boundary = boundary.replace(
        "type MirrorSession struct { client *AirPlayClient; sessionURI string; noAudio bool; audioStream *AudioStream; initialVolume *int; initialVolumeState string }\n", "",
    )
    boundary = boundary.replace("func (s *MirrorSession) Close() error { return nil }\n", "")
    boundary = boundary.replace(
        "type AirPlayClient struct { conn net.Conn; mu sync.Mutex; cseq atomic.Int64; encrypted bool; encReadKey []byte; encReadNonce uint64; authPassword string; authChallenge *digestChallenge }",
        "type AirPlayClient struct { host string; port int; sessionID string; info *ReceiverInfo; conn net.Conn; mu sync.Mutex; cseq atomic.Int64; encrypted bool; encReadKey []byte; encReadNonce uint64; authPassword string; authChallenge *digestChallenge; PairKeys *PairingKeys; PairingID string; fpKey, fpIV, FpEkey, streamKey, streamIV, fpAesKey []byte }",
    )
    boundary = boundary.replace(
        "func ProofSession(level *int, state string, exchange func([]byte)([]byte,error)) *MirrorSession { return &MirrorSession",
        "func ProofSession(level *int, state string, exchange func([]byte)([]byte,error)) *MirrorSession { if exchange==nil {exchange=func([]byte)([]byte,error){return []byte(\"RTSP/1.0 200 OK\\r\\nContent-Length: 0\\r\\n\\r\\n\"),nil}}; return &MirrorSession",
    )
    for declaration in (
        "type BroadcastSink struct{}\n", "func (*BroadcastSink) Close() {}\n",
        "func (*BroadcastSink) AsCapture() *ScreenCapture { return &ScreenCapture{} }\n",
        "type BroadcastCapture struct { Sinks int }\n",
        "func (b *BroadcastCapture) AddSink() *BroadcastSink { b.Sinks++;return &BroadcastSink{} }\n",
        "type ScreenCapture struct{}\n", "func (*ScreenCapture) Stop() {}\n",
    ):
        assert boundary.count(declaration) == 1, declaration
        boundary = boundary.replace(declaration, "")
    boundary = boundary.replace(
        "func (c *ProofConn) Write(p []byte)(int,error) { if c.Closed",
        "func (c *ProofConn) Write(p []byte)(int,error) { if bytes.HasPrefix(p,[]byte(\"TEARDOWN \")){c.ReadBuffer=bytes.NewReader([]byte(\"RTSP/1.0 200 OK\\r\\nContent-Length: 0\\r\\n\\r\\n\"));return len(p),nil}; if c.Closed",
    )
    files["internal/airplay/boundary.go"] = boundary
    files["internal/airplay/resolution_io.go"] = _RESOLUTION_AIRPLAY_IO
    setup_tests = sources["internal/airplay/mirror_setup_test.go"]
    files["internal/airplay/carried_test.go"] = support._VOLUME_AIRPLAY_TESTS + "\n" + "\n\n".join(
        extract_go_declaration(setup_tests, prefix)
        for prefix in (
            "func TestFitVideoSize(", "type resolutionFrameReader struct",
            "func (r *resolutionFrameReader) ReadVideoAccessUnit(", "type resolutionRecordingConn struct",
            "func (*resolutionRecordingConn) Read(", "func (*resolutionRecordingConn) Close(",
            "func (*resolutionRecordingConn) LocalAddr(", "func (*resolutionRecordingConn) RemoteAddr(",
            "func (*resolutionRecordingConn) SetDeadline(", "func (*resolutionRecordingConn) SetReadDeadline(",
            "func (*resolutionRecordingConn) SetWriteDeadline(", "func resolutionHEVCSPS(",
            "func TestResolutionHEVCEncodedSizeBeforeForward(",
        )
    ) + "\n" + _RESOLUTION_AIRPLAY_TESTS
    daemon_code = files.pop("internal/daemon/carried.go").replace('"fmt";', '"fmt"; "io"; "log";')
    files["internal/daemon/daemon.go"] = daemon_code + "\n" + "\n\n".join(
        extract_go_declaration(daemon, prefix)
        for prefix in (
            "func (d *Daemon) connectAndStream(", "func retryMirrorSetupAfterDigestChallenge(",
            "func normalizedVideoCaptureKey(", "func requiredPairingCredentialKind(",
            "func restoreSavedPairing(", "func (d *Daemon) mirrorStreamConfig(",
            "func (d *Daemon) prepareVideoCapture(", "func (d *Daemon) getOrStartPreparedCaptureGroup(",
            "func (d *Daemon) getOrStartCaptureGroup(", "func (d *Daemon) finishCaptureGroup(",
            "func (d *Daemon) detachCaptureGroupStreamsLocked(",
        )
    ) + "\n"
    files["internal/daemon/resolution.go"] = sources["internal/daemon/resolution.go"]
    files["internal/daemon/boundary.go"] = support._VOLUME_DAEMON_BOUNDARY.replace(
        "// Connection establishment is an external boundary; no networking or discovery.\n"
        "func (d *Daemon) connectAndStream(ctx context.Context, entry *activeStream, target string, port int, pin string) { <-ctx.Done() }\n", "",
    ).replace('"context"; ', "")
    tests = sources["internal/daemon/resolution_test.go"]
    daemon_tests = "\n\n".join(
        extract_go_declaration(tests, prefix)
        for prefix in (
            "func TestDecodeResolutionRequestStrict(", "func resolutionTestDaemon(",
            "func resolutionTestEntry(", "func TestDisconnectAttemptActiveAndDetachedFailure(",
            "func TestDisconnectAttemptLostReplyThenNewerAttempt(", "func TestDisconnectUnknownAttemptDoesNotMutate(",
            "func TestDisconnectAttemptJoinsInProgressCleanup(", "func resolutionAwait(",
            "func TestResolutionCompletionEvidenceLifetime(",
            "func TestResolutionSnapshotAndCredentialResume(", "func TestDisconnectOutcomeSerializerEnvelopes(",
            "func TestDisconnectAttemptTimeoutRetainsOwner(",
        )
    )
    files["internal/daemon/carried_test.go"] = support._VOLUME_DAEMON_TESTS + "\n" + daemon_tests + "\n" + _RESOLUTION_DAEMON_TESTS
    wrappers = sources["internal/daemon/daemonclient/client.go"]
    client_code = files.pop("internal/daemon/daemonclient/carried.go").replace(
        'import "doubletake/internal/daemon"', 'import ("doubletake/internal/airplay"; "doubletake/internal/daemon")',
    )
    files["internal/daemon/daemonclient/client.go"] = client_code + "\n" + "\n\n".join(
        extract_go_declaration(wrappers, prefix)
        for prefix in (
            "func (c *Client) ConnectWithOptions(", "func (c *Client) DisconnectAttempt(",
            "func copyBool(", "func copyInt(", "func copyVideoSize(",
        )
    ) + "\n"
    files["internal/daemon/daemonclient/carried_test.go"] = support._VOLUME_CLIENT_TESTS.replace(
        'import ("bytes"; "testing")', 'import ("bytes"; "fmt"; "testing"; "doubletake/internal/airplay")',
    ) + "\n" + _RESOLUTION_CLIENT_TESTS
    files["cmd/doubletake-ctl/carried_test.go"] = support._VOLUME_CLI_TESTS.replace(
        '"testing")', '"fmt"; "testing"; "doubletake/internal/airplay")',
    ) + "\n" + extract_go_declaration(
        sources["cmd/doubletake-ctl/resolution_test.go"], "func TestParseResolutionConnectAndDisconnect(",
    ) + "\n" + _RESOLUTION_CLI_TESTS
    return files


def materialize_carried_resolution_proof(destination: Path, *, source_root: Path) -> Path:
    resolved_root = source_root.resolve(strict=True)
    destination = destination.resolve()
    if destination == resolved_root or resolved_root in destination.parents or destination in resolved_root.parents:
        raise ValueError("proof destination must be separate from the persistent source root")
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    files = resolution_proof_files(_resolution_postimages(source_root=resolved_root), source_root=resolved_root)
    for relative, content in files.items():
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (destination / "source-root.txt").write_text(str(resolved_root) + "\n", encoding="utf-8")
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
            command, cwd=proof_root / package,
            env={**os.environ, "CGO_ENABLED": "0", "GOPROXY": "off", "GOSUMDB": "off", "GOTOOLCHAIN": "local", "GOWORK": "off", "GOFLAGS": ""},
            capture_output=True, text=True, timeout=120, check=False,
        )
        if result.returncode != 0:
            raise AssertionError(f"{package}:\n{result.stdout}{result.stderr}")
        outputs.append(result.stdout)
    traces = tuple(
        json.loads(line.removeprefix("TRACE_JSON="))
        for output in outputs for line in output.splitlines() if line.startswith("TRACE_JSON=")
    )
    if not traces:
        raise AssertionError("carried target-resolution proof emitted no traces")
    return traces


def carried_target_resolution_traces(proof_root: Path | None = None, *, source_root: Path | None = None) -> tuple[dict[str, object], ...]:
    if proof_root is not None:
        if source_root is None:
            raise ValueError("an explicit persistent source_root is required with proof_root")
        resolved_source_root = source_root.resolve(strict=True)
        resolved_proof_root = proof_root.resolve(strict=True)
        marker = resolved_proof_root / "source-root.txt"
        if not marker.is_file() or marker.read_text(encoding="utf-8").strip() != str(resolved_source_root):
            raise ValueError("proof tree source-root.txt does not match source_root")
        return _execute_proof(resolved_proof_root)
    resolved_source_root = (Path(__file__).resolve().parents[2] if source_root is None else source_root).resolve(strict=True)
    with TemporaryDirectory(prefix="av-resolution-") as directory:
        root = materialize_carried_resolution_proof(Path(directory) / "proof", source_root=resolved_source_root)
        return _execute_proof(root)


_RESOLUTION_AIRPLAY_IO = r'''package airplay

import (
	"context"
	"crypto/cipher"
	"errors"
	"io"
	"net"
	"sync"
	"time"
)

const (
	timingProtocolNTP                                      = "NTP"
	timingProtocolPTP                                      = "PTP"
	sessionInfoFallbackTimeout                             = 3 * time.Second
	failedMirrorSetupTeardownTimeout                       = 2 * time.Second
	audioLayoutControlPort           audioConnectionLayout = 0
	audioLayoutStreamConnections     audioConnectionLayout = 1
	audioSecurityChaCha              audioSecurityMode     = 1
	audioSecurityLegacyAES           audioSecurityMode     = 0
	audioRedundancyCount                                   = 1
	PairingCredentialNone            PairingCredential     = 0
	PairingCredentialPassword        PairingCredential     = 1
	PairingCredentialPIN             PairingCredential     = 2
)

type PairingCredential uint8
type PairingKeys struct{ SharedSecret, Ed25519Public, Ed25519Private []byte }
type SavedCredentials struct {
	RestoreToken, PairingID string
	PairKeys                *PairingKeys
}

func (*CredentialStore) Lookup(string) *SavedCredentials                          { return nil }
func (*CredentialStore) SavePairing(string, string, []byte, []byte, string) error { return nil }
func (*CredentialStore) SaveRestoreToken(string, string) error                    { return nil }
func (*SavedCredentials) HasPairingCredentials() bool                             { return false }
func (*AirPlayClient) RestorePairingCredentials(*SavedCredentials) error          { return nil }
func (*AirPlayClient) Pair(context.Context, string) error                         { return nil }
func (*AirPlayClient) PairVerify(context.Context) error                           { return nil }
func (*AirPlayClient) FairPlaySetup(context.Context) error                        { return nil }
func (*AirPlayClient) StartPINDisplay() error                                     { return nil }
func (*AirPlayClient) PairingProtocol() string                                    { return "fixture" }
func (c *AirPlayClient) SetPassword(value string)                                 { c.authPassword = value }

var ErrFairPlayUnsupported = errors.New("unsupported FairPlay")
var ErrAutomaticVideoCodecUnavailable = errors.New("automatic codec unavailable")

type plistNumber float64
type ReceiverInfo struct {
	Name, Model, DeviceID string
	Features              uint64
	Displays              []DisplayInfo
	RequiresPasswordFlag  bool
	CredentialKind        PairingCredential
}

func (i *ReceiverInfo) HasFeature(index uint) bool {
	return i != nil && i.Features&(uint64(1)<<index) != 0
}
func (i *ReceiverInfo) RequiresPassword() bool                       { return i != nil && i.RequiresPasswordFlag }
func (i *ReceiverInfo) RequiredPairingCredential() PairingCredential { return i.CredentialKind }

type ResolutionProofIO struct {
	Candidates         []VideoSize
	HEVC               bool
	UnusableHEVCFormat bool
	MediaFirst         bool
	Digest             bool
	SetupError         error
	Encoded            VideoSize
	EndVideo           <-chan struct{}
	CaptureEnd         <-chan struct{}
	BeforeEncodedRead  func()
	BeforeRefreshReturn func(int)
	OnCapture          func(int, int, VideoCodec) error
	OnPreparationClose func()
	SetupCalls         int
	Refreshes          int
	DialPort           int
}

var ProofIO *ResolutionProofIO

func ConfigureResolutionProof(config *ResolutionProofIO) (func(), error) {
	listener, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		return nil, err
	}
	config.DialPort = listener.Addr().(*net.TCPAddr).Port
	prior := ProofIO
	ProofIO = config
	go func() {
		for {
			conn, err := listener.Accept()
			if err != nil {
				return
			}
			go func() { defer conn.Close(); _, _ = io.Copy(io.Discard, conn) }()
		}
	}()
	return func() { ProofIO = prior; _ = listener.Close() }, nil
}
func proofInfo(size VideoSize) *ReceiverInfo {
	info := &ReceiverInfo{Name: "TV", DeviceID: "device", Displays: []DisplayInfo{{WidthPixels: plistNumber(size.Width), HeightPixels: plistNumber(size.Height), WidthPixelsMax: plistNumber(size.Width), HeightPixelsMax: plistNumber(size.Height)}}}
	if ProofIO != nil && ProofIO.HEVC {
		info.Features = uint64(1) << featureScreenMultiCodec
	}
	return info
}
func NewAirPlayClient(host string, port int) *AirPlayClient {
	return &AirPlayClient{host: "127.0.0.1", port: port, sessionID: "fixture", conn: &ProofConn{Exchange: func([]byte) ([]byte, error) { return []byte("RTSP/1.0 200 OK\r\nContent-Length: 0\r\n\r\n"), nil }}}
}
func NewAirPlayClientForDevice(device AirPlayDevice) *AirPlayClient {
	return NewAirPlayClient(device.IP, device.Port)
}
func (c *AirPlayClient) Connect(ctx context.Context) error {
	if ProofIO == nil {
		<-ctx.Done()
		return ctx.Err()
	}
	c.info = proofInfo(ProofIO.Candidates[0])
	return nil
}
func (c *AirPlayClient) GetInfo() (*ReceiverInfo, error) {
	if c.info == nil {
		c.info = proofInfo(VideoSize{Width: 1920, Height: 1080})
	}
	return c.info, nil
}
func (c *AirPlayClient) getInfoWithTimeout(time.Duration) (*ReceiverInfo, error) {
	index := ProofIO.Refreshes
	if index >= len(ProofIO.Candidates) {
		index = len(ProofIO.Candidates) - 1
	}
	c.info = proofInfo(ProofIO.Candidates[index])
	ProofIO.Refreshes++
	if ProofIO.BeforeRefreshReturn != nil {
		ProofIO.BeforeRefreshReturn(ProofIO.Refreshes)
	}
	return c.info, nil
}
func (c *AirPlayClient) applyReceiverInfoUpdate(map[string]interface{}, string) (*ReceiverInfo, error) {
	return c.info, nil
}
func (c *AirPlayClient) requestSetup(_ string, phase string, _ map[string]interface{}) (map[string]interface{}, map[string]string, time.Time, bool, bool, error) {
	if phase == "control" {
		ProofIO.SetupCalls++
		if ProofIO.SetupError != nil {
			return nil, nil, time.Now(), false, true, ProofIO.SetupError
		}
		if ProofIO.MediaFirst {
			return nil, nil, time.Now(), false, true, &HTTPStatusError{StatusCode: 405}
		}
	}
	if phase == "video stream" && ProofIO.Digest && ProofIO.SetupCalls == 1 {
		return nil, nil, time.Now(), false, true, ErrCredentialsRequired
	}
	response := map[string]interface{}{"skipRecord": true}
	if phase == "video stream" {
		response["streams"] = []interface{}{map[string]interface{}{"type": int64(110), "dataPort": int64(ProofIO.DialPort)}}
	}
	return response, map[string]string{}, time.Now(), true, true, nil
}
func (*AirPlayClient) teardownFailedMirrorSetup(string, time.Duration) error { return nil }
func (*AirPlayClient) closeUnsafeMirrorControlConnection()                   {}
func (*AirPlayClient) deriveStreamKeys() error                               { return nil }
func (*AirPlayClient) connectEventChannel(context.Context, int, *mediaClock) (net.Conn, error) {
	return nil, nil
}
func pairingClientName() string                     { return "fixture" }
func generateUUID() string                          { return "00000000-0000-4000-8000-000000000001" }
func uuidToMAC(string) string                       { return "00:00:00:00:00:01" }
func debugDumpPlist(string, map[string]interface{}) {}
func allocateConsecutiveUDPPortsInRange(count, _, _ int) ([]net.PacketConn, error) {
	ports := make([]net.PacketConn, 0, count)
	for len(ports) < count {
		conn, err := net.ListenPacket("udp4", "127.0.0.1:0")
		if err != nil {
			for _, port := range ports {
				port.Close()
			}
			return nil, err
		}
		ports = append(ports, conn)
	}
	return ports, nil
}
func ntpTimingResponder(ctx context.Context, _ net.PacketConn)         { <-ctx.Done() }
func sendNTPTimingProbes(context.Context, net.PacketConn, string, int) {}
func localIPForConnection(net.Conn) (string, error)                    { return "127.0.0.1", nil }

type audioSecurityMode uint8
type audioConnectionLayout uint8
type AudioCodec byte

func (AudioCodec) Info() (int64, int64, int64, int64, int64, int64) { return 2, 352, 0, 0, 0, 0 }
func useAudioRedundancy(AudioCodec) bool                            { return false }
func (*AudioStream) Close()                                         {}

type receiverCompatibility struct {
	timing           string
	audioSecurity    audioSecurityMode
	audioConnections audioConnectionLayout
	audioCodec       AudioCodec
	audioRFC2198     bool
}

func compatibilityForReceiver(*ReceiverInfo, bool, bool) (receiverCompatibility, error) {
	return receiverCompatibility{timing: timingProtocolNTP}, nil
}
func (receiverCompatibility) sourceVersion() string       { return "280.33" }
func (receiverCompatibility) permitsLocalPTPClock() bool  { return false }
func (receiverCompatibility) fairPlayOnSessionRoot() bool { return false }
func generateAudioChaChaKey(io.Reader) ([]byte, error)    { return nil, nil }
func (*MirrorSession) setupAudioStream(int, int, []byte, []byte, []byte, audioSecurityMode, byte, uint32, bool, net.PacketConn, net.PacketConn) (*AudioStream, error) {
	return nil, nil
}

type screenLatencyTargets struct{ video, audio time.Duration }

func (s screenLatencyTargets) withMinimumVideoLead(value time.Duration) screenLatencyTargets {
	if value > s.video {
		s.video = value
		s.audio = value + 10*time.Millisecond
	}
	return s
}
func connectionLatencyHintForConnection(net.Conn) (int, string) { return 0, "fixture" }
func connectionLatencyHintName(int) string                      { return "fixture" }
func screenLatenciesForHint(int) screenLatencyTargets {
	return screenLatencyTargets{75 * time.Millisecond, 85 * time.Millisecond}
}
func samplesFor44k1(value time.Duration) uint32 { return uint32(value * 44100 / time.Second) }
func targetLatencyIsExplicit() bool             { return false }
func HasExplicitTargetLatency() bool            { return false }

type mediaClock struct{}

func (*mediaClock) configureFromSetup(map[string]interface{}, map[string]string, time.Time) error {
	return nil
}
func (*mediaClock) configureFromLocalClock() error                  { return nil }
func (*mediaClock) identity() uint64                                { return 1 }
func (*MirrorSession) frameTimeAt(time.Time) (uint64, uint64, bool) { return 1, 0, true }
func (*MirrorSession) monitorDataConnection(net.Conn)               {}
func (*MirrorSession) dataHeartbeatLoop(ctx context.Context)        { <-ctx.Done() }
func (*MirrorSession) feedbackLoop(ctx context.Context)             { <-ctx.Done() }

var chacha20poly1305 = struct {
	KeySize int
	New     func([]byte) (cipher.AEAD, error)
}{32, func([]byte) (cipher.AEAD, error) { return nil, errors.New("unused cipher boundary") }}

func deriveChaChaKey([]byte, int64) ([]byte, error)  { return nil, nil }
func deriveVideoKeys([]byte, int64) ([]byte, []byte) { return nil, nil }

type mirrorCipher struct{}

func newMirrorCipher([]byte, []byte) (*mirrorCipher, error) {
	return nil, errors.New("unused cipher boundary")
}
func (*mirrorCipher) EncryptFrame(value []byte) []byte { return value }

// Capture and encoded-frame fixtures supply I/O below production group selection.
type CaptureConfig struct {
	FPS, Bitrate, MaxWidth, MaxHeight int
	HWAccel, RestoreToken             string
	VideoCodec                        VideoCodec
	ShowCursor                        bool
	SaveRestoreToken                  func(string) error
}
type CapturePreparation struct {
	used   bool
	closed bool
}

func PrepareCapture(context.Context, CaptureConfig) (*CapturePreparation, error) {
	return &CapturePreparation{}, nil
}
func PrepareTestCapture(ctx context.Context, cfg CaptureConfig) (*CapturePreparation, error) {
	return PrepareCapture(ctx, cfg)
}
func (p *CapturePreparation) Close() {
	if p == nil || p.used || p.closed {
		return
	}
	p.closed = true
	if ProofIO != nil {
		if ProofIO.OnPreparationClose != nil {
			ProofIO.OnPreparationClose()
		}
	}
}
func (*CapturePreparation) AutomaticHEVCAvailable() bool        { return ProofIO != nil && ProofIO.HEVC }
func (*CapturePreparation) MeasuredVideoLatency() time.Duration { return 0 }
func (*CapturePreparation) Source() (SourceInfo, bool) {
	return SourceInfo{Type: 1, Width: 1920, Height: 1080, HasPosition: true}, true
}
func (p *CapturePreparation) StartWithContextAndCodec(_ context.Context, width, height int, codec VideoCodec) (*ScreenCapture, error) {
	if p.used || p.closed {
		return nil, errors.New("capture preparation has already been used")
	}
	p.used = true
	if ProofIO != nil && ProofIO.OnCapture != nil {
		if err := ProofIO.OnCapture(width, height, codec); err != nil {
			return nil, err
		}
	}
	return newProofCapture(), nil
}
func StartCapture(ctx context.Context, cfg CaptureConfig) (*ScreenCapture, error) {
	return (&CapturePreparation{}).StartWithContextAndCodec(ctx, cfg.MaxWidth, cfg.MaxHeight, cfg.VideoCodec)
}
func StartTestCapture(ctx context.Context, cfg CaptureConfig) (*ScreenCapture, error) {
	return StartCapture(ctx, cfg)
}
func MeasureVideoCaptureLatency(context.Context, *ScreenCapture, int) (time.Duration, error) {
	return 0, nil
}

type VideoAccessUnit struct {
	AnnexB []byte
	PTS    time.Time
}
type videoAccessUnitReader interface {
	ReadVideoAccessUnit() (VideoAccessUnit, error)
}
type ScreenCapture struct {
	frames   videoAccessUnitReader
	stopped  chan struct{}
	stopOnce sync.Once
}

func newProofCapture() *ScreenCapture           { return &ScreenCapture{stopped: make(chan struct{})} }
func (*ScreenCapture) Read([]byte) (int, error) { return 0, io.EOF }
func (c *ScreenCapture) ReadVideoAccessUnit() (VideoAccessUnit, error) {
	return c.frames.ReadVideoAccessUnit()
}
func (c *ScreenCapture) Stop() {
	if c.stopped != nil {
		c.stopOnce.Do(func() { close(c.stopped) })
	}
}

type BroadcastCapture struct {
	Sinks   int
	capture *ScreenCapture
}

func NewBroadcastCaptureWithFrameRate(capture *ScreenCapture, _ int) *BroadcastCapture {
	return &BroadcastCapture{capture: capture}
}
func (b *BroadcastCapture) Run() error {
	var end <-chan struct{}
	if ProofIO != nil {
		end = ProofIO.CaptureEnd
	}
	select {
	case <-b.capture.stopped:
	case <-end:
	}
	return io.EOF
}
func (b *BroadcastCapture) AddSink() *BroadcastSink { b.Sinks++; return &BroadcastSink{} }

type BroadcastSink struct{ capture *ScreenCapture }

func (b *BroadcastSink) Close() {
	if b.capture != nil {
		b.capture.Stop()
	}
}
func (b *BroadcastSink) AsCapture() *ScreenCapture {
	size := VideoSize{Width: 1920, Height: 1080}
	if ProofIO != nil && ProofIO.Encoded.Width > 0 {
		size = ProofIO.Encoded
	}
	c := newProofCapture()
	unit := proofH264AccessUnit(size)
	if ProofIO != nil && ProofIO.UnusableHEVCFormat {
		unit = []byte{
			0, 0, 0, 1, 0x40, 0x01,
			0, 0, 0, 1, 0x42, 0x01,
			0, 0, 0, 1, 0x44, 0x01,
			0, 0, 0, 1, 0x26, 0x01, 0x80,
		}
	}
	c.frames = &proofEncodedReader{unit: VideoAccessUnit{AnnexB: unit, PTS: time.Now()}, stop: c.stopped}
	b.capture = c
	return c
}

type proofEncodedReader struct {
	unit VideoAccessUnit
	read bool
	stop <-chan struct{}
}

func (r *proofEncodedReader) ReadVideoAccessUnit() (VideoAccessUnit, error) {
	if !r.read {
		r.read = true
		if ProofIO != nil && ProofIO.BeforeEncodedRead != nil {
			ProofIO.BeforeEncodedRead()
		}
		return r.unit, nil
	}
	if ProofIO != nil && ProofIO.EndVideo != nil {
		select {
		case <-ProofIO.EndVideo:
		case <-r.stop:
		}
	}
	return VideoAccessUnit{}, io.EOF
}
func proofH264AccessUnit(size VideoSize) []byte {
	bits := make([]byte, 0)
	writeUE := func(value int) {
		value++
		n := 0
		for v := value; v > 0; v >>= 1 {
			n++
		}
		for i := 1; i < n; i++ {
			bits = append(bits, 0)
		}
		for i := n - 1; i >= 0; i-- {
			bits = append(bits, byte(value>>i)&1)
		}
	}
	writeUE(0)
	writeUE(0)
	writeUE(0)
	writeUE(0)
	writeUE(1)
	bits = append(bits, 0)
	columns, rows := (size.Width+15)/16, (size.Height+15)/16
	writeUE(columns - 1)
	writeUE(rows - 1)
	bits = append(bits, 1, 1, 1)
	writeUE(0)
	writeUE((columns*16 - size.Width) / 2)
	writeUE(0)
	writeUE((rows*16 - size.Height) / 2)
	bits = append(bits, 0, 1)
	sps := []byte{0x67, 66, 0, 31}
	for offset := 0; offset < len(bits); offset += 8 {
		var value byte
		for i := 0; i < 8; i++ {
			value <<= 1
			if offset+i < len(bits) {
				value |= bits[offset+i]
			}
		}
		sps = append(sps, value)
	}
	var result []byte
	for _, nal := range [][]byte{sps, {0x68, 0xce, 0x06, 0xe2}, {0x65, 0x80}} {
		result = append(result, 0, 0, 0, 1)
		result = append(result, nal...)
	}
	return result
}
'''

_RESOLUTION_AIRPLAY_TESTS = r'''
func TestResolutionSetupEffectiveSizeSnapshot(t *testing.T) {
	io := &ResolutionProofIO{Candidates: []VideoSize{{Width: 3840, Height: 2160}}}
	restore, err := ConfigureResolutionProof(io)
	if err != nil {
		t.Fatal(err)
	}
	defer restore()
	client := NewAirPlayClient("127.0.0.1", 7000)
	if err := client.Connect(context.Background()); err != nil {
		t.Fatal(err)
	}
	maximum := VideoSize{Width: 1000, Height: 1000}
	session, err := client.SetupMirrorWithCalibratedVideoPreparation(context.Background(), StreamConfig{NoAudio: true, VideoCodec: VideoCodecH264, MaxResolution: &maximum}, func(width, height int, codec VideoCodec) (VideoPreparationResult, error) {
		if width != 1000 || height != 562 || codec != VideoCodecH264 {
			t.Fatal("setup_effective_size_not_fitted")
		}
		maximum.Width = 2000
		return VideoPreparationResult{}, nil
	})
	if err != nil {
		t.Fatal(err)
	}
	defer session.Close()
	size, ok := session.EffectiveVideoSize()
	if !ok || size != (VideoSize{Width: 1000, Height: 562}) {
		t.Fatal("setup_effective_size_scope_lost", size, ok)
	}
	if _, ok := session.EncodedVideoSize(); ok {
		t.Fatal("setup_published_actual_size_without_encoded_frame")
	}
	if !errors.Is(session.recordEncodedVideoSize(1002, 562), ErrResolutionUnsupported) {
		t.Fatal("setup_maximum_snapshot_changed")
	}
	fmt.Println("TRACE_JSON={\"trace\":\"setup_effective_size\",\"effective_width\":1000,\"effective_height\":562}")
}

func TestResolutionH264EncodedSizeBeforeForward(t *testing.T) {
	for _, width := range []int{1280, 1922} {
		t.Run(fmt.Sprint(width), func(t *testing.T) {
			maximum := VideoSize{Width: 1920, Height: 1080}
			conn := &resolutionRecordingConn{}
			session := &MirrorSession{dataConn: conn, maxResolution: &maximum, streamDone: make(chan struct{}), firstFrameSent: make(chan struct{})}
			reader := &resolutionFrameReader{units: []VideoAccessUnit{{AnnexB: proofH264AccessUnit(VideoSize{Width: width, Height: 720}), PTS: time.Now()}}}
			err := session.StreamFrames(context.Background(), &ScreenCapture{frames: reader}, 0)
			if width > maximum.Width {
				if !errors.Is(err, ErrResolutionUnsupported) || conn.Len() != 0 {
					t.Fatal("h264_oversize_forwarded", err, conn.Len())
				}
			} else {
				size, ok := session.EncodedVideoSize()
				if !ok || size != (VideoSize{Width: 1280, Height: 720}) || conn.Len() == 0 {
					t.Fatal("h264_actual_size_missing", size, ok, conn.Len())
				}
			}
		})
	}
	fmt.Println("TRACE_JSON={\"trace\":\"h264_actual_size\"}")
}

func resolutionUnusableH264AccessUnit() []byte {
	var unit []byte
	for _, nal := range [][]byte{{0x67, 0x42, 0x00, 0x1f}, {0x68, 0xce, 0x06, 0xe2}, {0x65, 0x80}} {
		unit = append(unit, 0, 0, 0, 1)
		unit = append(unit, nal...)
	}
	return unit
}

func TestResolutionH264UnusableSPSStopsBeforeForward(t *testing.T) {
	maximum := VideoSize{Width: 1920, Height: 1080}
	newSession := func(units ...VideoAccessUnit) (*MirrorSession, *resolutionRecordingConn, error) {
		connection := &resolutionRecordingConn{}
		session := &MirrorSession{
			dataConn: connection, maxResolution: &maximum, videoCodec: VideoCodecH264,
			streamDone: make(chan struct{}), firstFrameSent: make(chan struct{}),
		}
		reader := &resolutionFrameReader{units: units}
		err := session.StreamFrames(context.Background(), &ScreenCapture{frames: reader}, 0)
		return session, connection, err
	}
	invalid := VideoAccessUnit{AnnexB: resolutionUnusableH264AccessUnit(), PTS: time.Now()}
	initial, initialConn, initialErr := newSession(invalid)
	if !errors.Is(initialErr, ErrResolutionUnsupported) || initialConn.Len() != 0 {
		t.Fatal("h264_unusable_initial_sps_forwarded", initialErr, initialConn.Len())
	}
	if _, ok := initial.EncodedVideoSize(); ok {
		t.Fatal("h264_unusable_initial_sps_published_size")
	}

	valid := VideoAccessUnit{AnnexB: proofH264AccessUnit(VideoSize{Width: 1280, Height: 720}), PTS: time.Now()}
	baseline, baselineConn, baselineErr := newSession(valid)
	if baselineErr == nil || baselineConn.Len() == 0 {
		t.Fatal("h264_valid_control_did_not_forward", baselineErr, baselineConn.Len())
	}
	if size, ok := baseline.EncodedVideoSize(); !ok || size != (VideoSize{Width: 1280, Height: 720}) {
		t.Fatal("h264_valid_control_size_missing", size, ok)
	}
	updated, updatedConn, updatedErr := newSession(valid, invalid)
	if !errors.Is(updatedErr, ErrResolutionUnsupported) || updatedConn.Len() != baselineConn.Len() {
		t.Fatal("h264_unusable_update_forwarded", updatedErr, updatedConn.Len(), baselineConn.Len())
	}
	if _, ok := updated.EncodedVideoSize(); ok {
		t.Fatal("h264_unusable_update_retained_stale_size")
	}
	fmt.Println("TRACE_JSON={\"trace\":\"h264_unusable_sps_refused\"}")
}

func TestResolutionCandidateAndCodecPrecedenceIgnoresMaximum(t *testing.T) {
	info := &ReceiverInfo{
		Features: uint64(1) << featureScreenMultiCodec,
		Displays: []DisplayInfo{{
			WidthPixels: 1280, HeightPixels: 720,
			WidthPixelsMax: 3840, HeightPixelsMax: 2160,
		}},
	}
	maximum := &VideoSize{Width: 1920, Height: 1080}
	withoutMaximum, err := info.selectVideo(VideoCodecAuto, true)
	if err != nil {
		t.Fatal(err)
	}
	withMaximum, err := info.selectVideo(VideoCodecAuto, true, maximum)
	if err != nil {
		t.Fatal(err)
	}
	if withMaximum != withoutMaximum {
		t.Fatalf("candidate_or_codec_changed_with_maximum: auto=%+v capped=%+v", withoutMaximum, withMaximum)
	}
	fitted, err := FitVideoSize(VideoSize{Width: withMaximum.width, Height: withMaximum.height}, maximum)
	if err != nil || fitted != (VideoSize{Width: 1280, Height: 720}) {
		t.Fatal("selected_candidate_not_fitted_after_selection", fitted, err)
	}
	explicitHEVC, err := info.selectVideo(VideoCodecHEVC, true)
	if err != nil || explicitHEVC.codec != VideoCodecHEVC || explicitHEVC.width != 3840 || explicitHEVC.height != 2160 {
		t.Fatal("explicit_hevc_selection_changed", explicitHEVC, err)
	}
	fallbackH264, err := info.selectVideo(VideoCodecH264, false)
	if err != nil || fallbackH264.codec != VideoCodecH264 || fallbackH264.width != 1280 || fallbackH264.height != 720 {
		t.Fatal("h264_fallback_selection_changed", fallbackH264, err)
	}
	fmt.Println("TRACE_JSON={\"trace\":\"candidate_codec_equivalence\",\"codec\":\"h264\",\"width\":1280,\"height\":720}")
}
'''

_RESOLUTION_CLI_TESTS = r'''
func TestResolutionAttemptBearingCLIConnectRequiresTarget(t *testing.T) {
	request, err := parseConnectArgs([]string{"--attempt-id", "A", "credential-canary"})
	if err == nil || request.Target != "" {
		t.Fatalf("targetless attempt-bearing CLI connect was accepted: %+v", request)
	}
	fmt.Println("TRACE_JSON={\"trace\":\"cli_attempt_target_required\"}")
}
'''

_RESOLUTION_DAEMON_TESTS = r'''
func resolutionWorker(d *Daemon, entry *activeStream) {
	defer close(entry.streamDone)
	d.connectAndStream(context.Background(), entry, entry.deviceIP, 7000, "")
}

func configuredResolutionDaemon(t *testing.T, io *airplay.ResolutionProofIO, maximum airplay.VideoSize) (*Daemon, *activeStream) {
	t.Helper()
	restore, err := airplay.ConfigureResolutionProof(io)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(restore)
	entry := resolutionTestEntry("192.0.2.10", "00000000-0000-4000-8000-000000000001", make(chan struct{}))
	entry.state = StateConnecting
	entry.maxResolution = copyVideoSize(&maximum)
	entry.credentialCh = make(chan string, 1)
	if io.Digest {
		entry.credentialCh <- "credential-canary"
	}
	d := resolutionTestDaemon(entry)
	d.cfg = Config{NoAudio: true, VideoCodec: airplay.VideoCodecAuto, FPS: 30}
	return d, entry
}

func TestResolutionAliasesRejectedBeforeLegacyDecode(t *testing.T) {
	target := "192.0.2.10"
	attempt := "A"
	key := resolutionAttemptKey{target: target, attemptID: attempt}
	requests := []string{
		`{"cmd":"disconnect","target":"192.0.2.10","ATTEMPT_ID":"A","RESOLUTION_FAILURE_ACK":true,"pin":"forbidden-member"}`,
		`{"cmd":"disconnect","target":"192.0.2.10","Attempt_Id":"A","ATTEMPT_ID":"A","Resolution_Failure_Ack":true}`,
		`{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"A","ATTEMPT_ID":"A","resolution_failure_ack":true}`,
		`{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"A","resolution_failure_ack":false}`,
		`{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"A","resolution_failure_ack":null}`,
		`{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"A","resolution_failure_ack":true,"pin":"forbidden-member"}`,
		`{"cmd":"connect","target":"192.0.2.10","attempt_id":"A","resolution_failure_ack":true}`,
	}
	for _, wire := range requests {
		d := resolutionTestDaemon()
		d.resolutionFailures[key] = ResolutionFailure{Target: target, AttemptID: attempt, Code: "resolution_unsupported"}
		response := socket(t, d, wire)
		if response.OK || response.Code != "invalid_input" || response.Error != "invalid_input" {
			t.Fatalf("resolution alias or forbidden member was accepted: %s => %+v", wire, response)
		}
		if len(d.resolutionFailures) != 1 || len(d.resolutionCompleted) != 0 {
			t.Fatalf("invalid request changed attempt state for %s", wire)
		}
		encoded, err := json.Marshal(response)
		if err != nil || strings.Contains(string(encoded), "forbidden-member") {
			t.Fatalf("invalid request leaked forbidden member: %s", encoded)
		}
	}
	fmt.Println("TRACE_JSON={\"trace\":\"resolution_aliases_refused\"}")
}

func TestAttemptBearingConnectRequiresExplicitTarget(t *testing.T) {
	target := "192.0.2.10"
	attempt := "00000000-0000-4000-8000-000000000001"
	entry := resolutionTestEntry(target, attempt, make(chan struct{}))
	entry.state = StatePINRequired
	entry.credentialCh = make(chan string, 1)
	d := resolutionTestDaemon(entry)
	wire := `{"cmd":"connect","attempt_id":"00000000-0000-4000-8000-000000000001","pin":"credential-canary"}`
	response := socket(t, d, wire)
	if response.OK || response.Code != "invalid_input" || response.Error != "invalid_input" {
		t.Fatalf("targetless attempt resume was accepted: %+v", response)
	}
	if d.streams[target] != entry || entry.state != StatePINRequired || len(entry.credentialCh) != 0 {
		t.Fatal("targetless resume changed prompt ownership or delivered credentials")
	}
	response = d.handleConnect(Request{Cmd: "connect", AttemptID: attempt, Pin: "credential-canary"})
	if response.OK || response.Code != "invalid_input" || response.Error != "invalid_input" {
		t.Fatalf("typed targetless attempt resume was accepted: %+v", response)
	}
	if d.streams[target] != entry || entry.state != StatePINRequired || len(entry.credentialCh) != 0 {
		t.Fatal("typed targetless resume changed prompt ownership or delivered credentials")
	}
	fmt.Println("TRACE_JSON={\"trace\":\"attempt_target_required\"}")
}

func TestResolutionFitAfterRefreshFallbackAndDigestRetry(t *testing.T) {
	maximum := airplay.VideoSize{Width: 1920, Height: 1080}
	for _, mode := range []string{"refresh", "fallback", "digest", "media_first", "hevc"} {
		t.Run(mode, func(t *testing.T) {
			io := &airplay.ResolutionProofIO{Candidates: []airplay.VideoSize{{Width: 3840, Height: 2160}, {Width: 32768, Height: 18432}}}
			io.Digest = mode == "digest"
			io.MediaFirst = mode == "media_first"
			io.HEVC = mode == "fallback" || mode == "media_first" || mode == "hevc"
			var sizes []airplay.VideoSize
			var codecs []airplay.VideoCodec
			var associations []*videoCaptureGroup
			var d *Daemon
			var entry *activeStream
			io.OnCapture = func(width, height int, codec airplay.VideoCodec) error {
				if width > maximum.Width || height > maximum.Height {
					t.Fatal(mode + "_effective_width_exceeded_maximum")
				}
				sizes = append(sizes, airplay.VideoSize{Width: width, Height: height})
				codecs = append(codecs, codec)
				d.mu.Lock()
				associations = append(associations, entry.captureGroup)
				d.mu.Unlock()
				if mode == "fallback" && codec == airplay.VideoCodecHEVC {
					return airplay.ErrAutomaticVideoCodecUnavailable
				}
				return nil
			}
			d, entry = configuredResolutionDaemon(t, io, maximum)
			resolutionWorker(d, entry)
			d.streamWorkers.Wait()
			if len(sizes) == 0 {
				t.Fatal("production_capture_preparation_missing")
			}
			if *entry.maxResolution != maximum {
				t.Fatal("setup_changed_snapshotted_maximum")
			}
			if mode == "digest" {
				if io.SetupCalls != 2 || io.Refreshes != 2 {
					t.Fatal("digest_retry_did_not_execute_setup_twice", io.SetupCalls, io.Refreshes)
				}
			} else if io.SetupCalls != 1 || io.Refreshes != 1 {
				t.Fatal("unexpected_setup_refresh_count", io.SetupCalls, io.Refreshes)
			}
			if mode == "fallback" {
				if len(codecs) != 1 || codecs[0] != airplay.VideoCodecH264 {
					t.Fatal("automatic_resolution_changed_candidate_precedence", codecs)
				}
			}
			if mode == "media_first" && codecs[0] != airplay.VideoCodecH264 {
				t.Fatal("media_first_selection_did_not_use_h264")
			}
			if mode == "hevc" && codecs[0] != airplay.VideoCodecH264 {
				t.Fatal("automatic_resolution_changed_candidate_precedence", codecs)
			}
			size := sizes[len(sizes)-1]
			payload := map[string]interface{}{
				"trace": mode + "_preserves_cap", "attempt_id": entry.attemptID,
				"expected_attempt_id": "00000000-0000-4000-8000-000000000001",
				"maximum_width":       maximum.Width, "maximum_height": maximum.Height,
				"effective_width": size.Width, "effective_height": size.Height,
				"digest_effective_width": size.Width, "digest_effective_height": size.Height,
				"codec": codecs[len(codecs)-1], "setup_calls": io.SetupCalls, "refreshes": io.Refreshes,
				"raw_candidate_width": io.Candidates[io.Refreshes-1].Width,
			}
			encoded, _ := json.Marshal(payload)
			fmt.Printf("TRACE_JSON=%s\n", encoded)
		})
	}
}

func TestResolutionCaptureGroupsAndEncodedSize(t *testing.T) {
	t.Run("changed_fitted_key", func(t *testing.T) {
		maximum := airplay.VideoSize{Width: 1920, Height: 1080}
		io := &airplay.ResolutionProofIO{Candidates: []airplay.VideoSize{{Width: 1920, Height: 1080}, {Width: 1280, Height: 720}}, Digest: true, Encoded: airplay.VideoSize{Width: 1280, Height: 720}}
		d, entry := configuredResolutionDaemon(t, io, maximum)
		oldKey := normalizedVideoCaptureKey(1920, 1080, airplay.VideoCodecH264)
		oldGroup := &videoCaptureGroup{key: oldKey, broadcast: &airplay.BroadcastCapture{}}
		other := resolutionTestEntry("192.0.2.20", "B", nil)
		other.captureGroup = oldGroup
		d.streams[other.deviceIP] = other
		d.captureGroups[oldKey] = oldGroup
		var newGroup *videoCaptureGroup
		io.OnCapture = func(width, height int, codec airplay.VideoCodec) error {
			d.mu.Lock()
			newGroup = entry.captureGroup
			d.mu.Unlock()
			if width != 1280 || height != 720 || codec != airplay.VideoCodecH264 {
				t.Fatal("changed_fitted_key_reused")
			}
			return nil
		}
		resolutionWorker(d, entry)
		d.streamWorkers.Wait()
		if newGroup == nil || newGroup == oldGroup {
			t.Fatal("changed_fitted_key_reused")
		}
		if other.captureGroup != oldGroup || d.captureGroups[oldKey] != oldGroup {
			t.Fatal("unaffected_member_group_changed")
		}
		if io.SetupCalls != 2 || io.Refreshes != 2 {
			t.Fatal("changed_key_retry_missing")
		}
		fmt.Printf("TRACE_JSON={\"trace\":\"changed_fitted_key\",\"old_group_id\":%q,\"new_group_id\":%q,\"unaffected_member_group_id\":%q,\"codec\":\"h264\",\"attempt_id\":%q,\"effective_width\":1280,\"effective_height\":720}\n", fmt.Sprintf("%p", oldGroup), fmt.Sprintf("%p", newGroup), fmt.Sprintf("%p", other.captureGroup), entry.attemptID)
	})
}

func TestResolutionDecodeFailureEnvelope(t *testing.T) {
	for _, streaming := range []bool{false, true} {
		t.Run(fmt.Sprint(streaming), func(t *testing.T) {
			d := resolutionTestDaemon()
			expected := StateIdle
			if streaming {
				d.streams["192.0.2.10"] = resolutionTestEntry("192.0.2.10", "A", nil)
				expected = StateStreaming
			}
			for _, wire := range []string{
				`{"cmd":"connect","target":"192.0.2.10","max_resolution":null,"attempt_id":"A"}`,
				`{"cmd":"connect","target":"192.0.2.10","max_resolution":{"width":1920,"width":1920,"height":1080},"attempt_id":"A"}`,
				`{"cmd":"disconnect","target":"192.0.2.10","attempt_id":"A","resolution_failure_ack":false}`,
			} {
				r := socket(t, d, wire)
				if r.OK || r.Code != "invalid_input" || r.Error != "invalid_input" || r.State != expected {
					t.Fatalf("resolution_decode_envelope_missing: %+v", r)
				}
				if streaming && (len(d.streams) != 1 || len(d.resolutionCompleted) != 0) {
					t.Fatal("invalid_input_mutated_stream")
				}
				wireJSON, _ := json.Marshal(r)
				var fields map[string]interface{}
				_ = json.Unmarshal(wireJSON, &fields)
				if _, ok := fields["has_audio"]; !ok {
					t.Fatal("invalid_input_audio_fields_missing")
				}
				if _, ok := fields["audio_muted"]; !ok {
					t.Fatal("invalid_input_audio_fields_missing")
				}
			}
		})
	}
	fmt.Println("TRACE_JSON={\"trace\":\"invalid_input_envelope\"}")
}

func TestLegacyDisconnectRecordsResolutionCompletion(t *testing.T) {
	for _, target := range []string{"192.0.2.10", ""} {
		t.Run(target, func(t *testing.T) {
			done := make(chan struct{})
			entry := resolutionTestEntry("192.0.2.10", "A", done)
			entry.resolutionFailure = true
			entered := make(chan struct{})
			entry.cancelFn = func() { close(entered) }
			d := resolutionTestDaemon(entry)
			key := resolutionAttemptKey{target: entry.deviceIP, attemptID: "A"}
			response := make(chan Response, 1)
			go func() { response <- d.handleDisconnect(Request{Cmd: "disconnect", Target: target}) }()
			<-entered
			d.mu.Lock()
			owner := d.resolutionRetiring[key]
			_, premature := d.resolutionCompleted[key]
			d.mu.Unlock()
			if owner == nil {
				close(done)
				t.Fatal("legacy_retiring_owner_missing")
			}
			if premature {
				close(done)
				t.Fatal("legacy_completion_before_worker_settlement")
			}
			if !d.mu.TryLock() {
				close(done)
				t.Fatal("legacy_wait_held_daemon_mutex")
			}
			d.mu.Unlock()
			select {
			case r := <-response:
				close(done)
				t.Fatalf("legacy_returned_before_worker_settlement: %+v", r)
			case <-time.After(20 * time.Millisecond):
			}
			close(done)
			if r := <-response; !r.OK {
				t.Fatal(r)
			}
			d.streamWorkers.Wait()
			if _, ok := d.resolutionCompleted[key]; !ok {
				t.Fatal("legacy_completion_evidence_missing")
			}
			newer := resolutionTestEntry(entry.deviceIP, "B", nil)
			d.streams[entry.deviceIP] = newer
			r := d.handleDisconnect(Request{Cmd: "disconnect", Target: entry.deviceIP, AttemptID: "A", ResolutionFailureAck: true})
			if !r.OK || r.DisconnectOutcome != DisconnectAlreadyRetired || d.streams[entry.deviceIP] != newer {
				t.Fatal("legacy_completion_did_not_isolate_newer_attempt", r)
			}
		})
	}
	fmt.Println("TRACE_JSON={\"trace\":\"legacy_completion\"}")
}

func TestResolutionSetupFailureRetiringOwner(t *testing.T) {
	io := &airplay.ResolutionProofIO{Candidates: []airplay.VideoSize{{Width: 1920, Height: 1080}}, SetupError: airplay.ErrResolutionUnsupported}
	d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 1920, Height: 1080})
	entered, release := make(chan struct{}), make(chan struct{})
	var once sync.Once
	defer once.Do(func() { close(release) })
	entry.cancelFn = func() { close(entered); <-release }
	workerDone := make(chan struct{})
	go func() { defer close(workerDone); resolutionWorker(d, entry) }()
	<-entered
	key := resolutionAttemptKey{target: entry.deviceIP, attemptID: entry.attemptID}
	d.mu.Lock()
	owner := d.resolutionRetiring[key]
	failures := len(d.resolutionFailures)
	d.mu.Unlock()
	if owner == nil {
		t.Fatal("setup_failure_retiring_owner_missing")
	}
	if failures != 0 {
		t.Fatal("setup_failure_published_before_cleanup")
	}
	ack := make(chan Response, 1)
	go func() {
		ack <- d.handleDisconnect(Request{Cmd: "disconnect", Target: entry.deviceIP, AttemptID: entry.attemptID, ResolutionFailureAck: true})
	}()
	select {
	case r := <-ack:
		t.Fatalf("setup_failure_ack_returned_before_cleanup: %+v", r)
	case <-time.After(20 * time.Millisecond):
	}
	once.Do(func() { close(release) })
	<-workerDone
	r := <-ack
	if !r.OK || r.DisconnectOutcome != DisconnectFailureAcknowledged {
		t.Fatal(r)
	}
	d.streamWorkers.Wait()
	fmt.Println("TRACE_JSON={\"trace\":\"setup_failure_joined\"}")
}

func TestResolutionSetupFailureAfterCaptureRetirement(t *testing.T) {
	for _, mode := range []string{"natural", "newer_attempt", "explicit_stop"} {
		t.Run(mode, func(t *testing.T) {
			paused, resume, endCapture := make(chan struct{}), make(chan struct{}), make(chan struct{})
			var resumeOnce sync.Once
			var prepared []airplay.VideoSize
			io := &airplay.ResolutionProofIO{
				Candidates: []airplay.VideoSize{{Width: 1920, Height: 1920}, {Width: 1080, Height: 1920}},
				Digest: true, CaptureEnd: endCapture,
				BeforeRefreshReturn: func(refresh int) {
					if refresh == 2 {
						close(paused)
						<-resume
					}
				},
				OnCapture: func(width, height int, _ airplay.VideoCodec) error {
					prepared = append(prepared, airplay.VideoSize{Width: width, Height: height})
					return nil
				},
			}
			d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 2, Height: 2})
			ctx, cancel := context.WithCancel(context.Background())
			entry.cancelFn = cancel
			workerDone := make(chan struct{})
			d.streamWorkers.Add(1)
			go func() {
				defer close(workerDone)
				defer d.streamWorkers.Done()
				defer close(entry.streamDone)
				d.connectAndStream(ctx, entry, entry.deviceIP, 7000, "")
			}()
			t.Cleanup(func() {
				resumeOnce.Do(func() { close(resume) })
				cancel()
				<-workerDone
				d.streamWorkers.Wait()
			})
			select {
			case <-paused:
			case <-workerDone:
				t.Fatal("digest_retry_did_not_reach_second_refresh")
			case <-time.After(time.Second):
				t.Fatal("digest_retry_refresh_barrier_timed_out")
			}
			key := resolutionAttemptKey{target: entry.deviceIP, attemptID: entry.attemptID}
			request := Request{Cmd: "disconnect", Target: key.target, AttemptID: key.attemptID, ResolutionFailureAck: true}
			stopped := make(chan Response, 1)
			if mode == "explicit_stop" {
				go func() { stopped <- d.handleDisconnect(request) }()
			} else {
				close(endCapture)
			}
			await(t, func() bool {
				d.mu.Lock()
				defer d.mu.Unlock()
				owner := d.resolutionRetiring[key]
				return d.streams[key.target] != entry && owner != nil && owner.entry == entry && ctx.Err() != nil
			})
			d.mu.Lock()
			premature := len(d.resolutionFailures) + len(d.resolutionCompleted)
			d.mu.Unlock()
			if premature != 0 {
				t.Fatal("late_setup_published_before_worker_settlement")
			}
			var newer *activeStream
			var newerGroup *videoCaptureGroup
			newerCancelled := make(chan struct{}, 1)
			if mode == "newer_attempt" {
				newer = resolutionTestEntry(key.target, "B", nil)
				newer.cancelFn = func() { newerCancelled <- struct{}{} }
				newerGroup = &videoCaptureGroup{key: normalizedVideoCaptureKey(1280, 720, airplay.VideoCodecH264), broadcast: &airplay.BroadcastCapture{}}
				newer.captureGroup = newerGroup
				d.mu.Lock()
				d.streams[key.target] = newer
				d.captureGroups[newerGroup.key] = newerGroup
				d.mu.Unlock()
			}
			resumeOnce.Do(func() { close(resume) })
			<-workerDone
			d.streamWorkers.Wait()
			status := d.handleStatus()
			d.mu.Lock()
			_, completed := d.resolutionCompleted[key]
			classified := entry.resolutionFailure
			d.mu.Unlock()
			if io.SetupCalls != 2 || io.Refreshes != 2 || len(prepared) != 1 || prepared[0] != (airplay.VideoSize{Width: 2, Height: 2}) {
				t.Fatal("late_setup_did_not_execute_production_digest_fit", io.SetupCalls, io.Refreshes, prepared)
			}
			var acknowledgement Response
			if mode == "explicit_stop" {
				acknowledgement = <-stopped
				if !completed || len(status.ResolutionFailures) != 0 || !acknowledgement.OK || acknowledgement.DisconnectOutcome != DisconnectActiveStopped {
					t.Fatalf("late_setup_overrode_explicit_stop: completed=%t status=%+v acknowledgement=%+v", completed, status, acknowledgement)
				}
				retry := d.handleDisconnect(request)
				if !retry.OK || retry.DisconnectOutcome != DisconnectAlreadyRetired {
					t.Fatal("late_setup_explicit_stop_completion_lost", retry)
				}
			} else {
				want := ResolutionFailure{Target: key.target, AttemptID: key.attemptID, Code: "resolution_unsupported"}
				if !classified || completed || len(status.ResolutionFailures) != 1 || status.ResolutionFailures[0] != want || status.Error != "" {
					t.Fatalf("late_setup_resolution_failure_lost: classified=%t completed=%t status=%+v", classified, completed, status)
				}
				acknowledgement = d.handleDisconnect(request)
				if !acknowledgement.OK || acknowledgement.DisconnectOutcome != DisconnectFailureAcknowledged || acknowledgement.Target != key.target || acknowledgement.AttemptID != key.attemptID {
					t.Fatal("late_setup_resolution_failure_not_acknowledged", acknowledgement)
				}
			}
			if newer != nil {
				d.mu.Lock()
				unchanged := d.streams[key.target] == newer && newer.captureGroup == newerGroup && d.captureGroups[newerGroup.key] == newerGroup && !newer.resolutionFailure
				d.mu.Unlock()
				if !unchanged || len(newerCancelled) != 0 || acknowledgement.State != StateStreaming {
					t.Fatal("late_setup_changed_newer_attempt", acknowledgement)
				}
			}
			payload := map[string]interface{}{
				"trace": "late_setup_" + mode, "attempt_id": key.attemptID,
				"maximum_width": 2, "maximum_height": 2, "setup_calls": io.SetupCalls, "refreshes": io.Refreshes,
				"prepared_width": prepared[0].Width, "prepared_height": prepared[0].Height,
				"completed_before_ack": completed, "status": status, "acknowledgement": acknowledgement,
				"newer_resources_unchanged": newer != nil,
			}
			encoded, err := json.Marshal(payload)
			if err != nil {
				t.Fatal(err)
			}
			fmt.Printf("TRACE_JSON=%s\n", encoded)
		})
	}
}

func TestEncodedResolutionFailureIsDetached(t *testing.T) {
	io := &airplay.ResolutionProofIO{Candidates: []airplay.VideoSize{{Width: 1920, Height: 1080}}, Encoded: airplay.VideoSize{Width: 1922, Height: 1080}}
	d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 1920, Height: 1080})
	resolutionWorker(d, entry)
	d.streamWorkers.Wait()
	r := d.handleStatus()
	if len(r.ResolutionFailures) != 1 || len(d.resolutionCompleted) != 0 {
		t.Fatalf("encoded_resolution_failure_was_completed: %+v", r)
	}
	if r.ResolutionFailures[0].AttemptID != entry.attemptID {
		t.Fatal("encoded_failure_lost_attempt")
	}
	t.Run("capture_retired", func(t *testing.T) {
		entered, release, endCapture := make(chan struct{}), make(chan struct{}), make(chan struct{})
		var once sync.Once
		defer once.Do(func() { close(release) })
		io := &airplay.ResolutionProofIO{
			Candidates:        []airplay.VideoSize{{Width: 1920, Height: 1080}},
			Encoded:           airplay.VideoSize{Width: 1922, Height: 1080},
			CaptureEnd:        endCapture,
			BeforeEncodedRead: func() { close(entered); <-release },
		}
		d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 1920, Height: 1080})
		finished := make(chan struct{})
		go func() { defer close(finished); resolutionWorker(d, entry) }()
		<-entered
		close(endCapture)
		key := resolutionAttemptKey{target: entry.deviceIP, attemptID: entry.attemptID}
		await(t, func() bool {
			d.mu.Lock()
			defer d.mu.Unlock()
			return d.streams[entry.deviceIP] == nil && d.resolutionRetiring[key] != nil
		})
		once.Do(func() { close(release) })
		<-finished
		d.streamWorkers.Wait()
		status := d.handleStatus()
		if len(status.ResolutionFailures) != 1 || len(d.resolutionCompleted) != 0 {
			t.Fatalf("encoded_resolution_failure_was_completed_after_capture_retired: %+v", status)
		}
	})
	fmt.Println("TRACE_JSON={\"trace\":\"encoded_resolution_failure\"}")
}

func TestResolutionFailurePublishedAfterCleanup(t *testing.T) {
	io := &airplay.ResolutionProofIO{Candidates: []airplay.VideoSize{{Width: 1920, Height: 1080}}, SetupError: airplay.ErrResolutionUnsupported}
	d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 1920, Height: 1080})
	entered, release := make(chan struct{}), make(chan struct{})
	var once sync.Once
	defer once.Do(func() { close(release) })
	io.OnPreparationClose = func() { close(entered); <-release }
	workerDone := make(chan struct{})
	go func() { defer close(workerDone); resolutionWorker(d, entry) }()
	<-entered
	d.mu.Lock()
	count := len(d.resolutionFailures) + len(d.resolutionCompleted)
	d.mu.Unlock()
	if count != 0 {
		t.Fatal("resolution_failure_published_before_worker_cleanup")
	}
	once.Do(func() { close(release) })
	<-workerDone
	d.streamWorkers.Wait()
	status := d.handleStatus()
	if status.Error != "" || len(status.ResolutionFailures) != 1 || len(d.resolutionCompleted) != 0 {
		t.Fatalf("resolution_failure_status_has_generic_error: %+v", status)
	}
	encoded, _ := json.Marshal(status)
	fmt.Printf("TRACE_JSON={\"trace\":\"failure_published_after_cleanup\",\"cleanup_finished\":true,\"failure_code\":\"resolution_unsupported\",\"attempt_id\":%q,\"status\":%s}\n", entry.attemptID, encoded)
}

func TestResolutionStatusEnvelopes(t *testing.T) {
	end := make(chan struct{})
	var once sync.Once
	defer once.Do(func() { close(end) })
	io := &airplay.ResolutionProofIO{Candidates: []airplay.VideoSize{{Width: 1920, Height: 1080}}, Encoded: airplay.VideoSize{Width: 996, Height: 560}, EndVideo: end}
	d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 1000, Height: 1000})
	finished := make(chan struct{})
	go func() { defer close(finished); resolutionWorker(d, entry) }()
	await(t, func() bool {
		status := d.handleStatus()
		return len(status.Streams) == 1 && status.Streams[0].VideoWidth == 996
	})
	status := d.handleStatus()
	stream := status.Streams[0]
	if stream.AttemptID != entry.attemptID || stream.Source == nil || stream.Source.Width != 1920 || stream.Source.Height != 1080 || stream.EffectiveWidth != 1000 || stream.EffectiveHeight != 562 || stream.VideoWidth != 996 || stream.VideoHeight != 560 {
		t.Fatal("status_actual_size_not_encoded_evidence", stream)
	}
	encoded, _ := json.Marshal(status)
	fmt.Printf("TRACE_JSON={\"trace\":\"status_actual_size\",\"source_width\":1920,\"source_height\":1080,\"effective_width\":1000,\"effective_height\":562,\"video_width\":996,\"video_height\":560,\"status\":%s}\n", encoded)
	once.Do(func() { close(end) })
	<-finished
	d.streamWorkers.Wait()
}

func TestResolutionHEVCUnusableFormatPublishesCorrelatedRefusal(t *testing.T) {
	io := &airplay.ResolutionProofIO{
		Candidates: []airplay.VideoSize{{Width: 1920, Height: 1080}},
		HEVC: true, UnusableHEVCFormat: true,
	}
	d, entry := configuredResolutionDaemon(t, io, airplay.VideoSize{Width: 1920, Height: 1080})
	d.cfg.VideoCodec = airplay.VideoCodecHEVC
	resolutionWorker(d, entry)
	d.streamWorkers.Wait()

	status := d.handleStatus()
	key := resolutionAttemptKey{target: entry.deviceIP, attemptID: entry.attemptID}
	_, completed := d.resolutionCompleted[key]
	if len(status.ResolutionFailures) != 1 || completed || len(status.Streams) != 0 {
		t.Fatalf("hevc_unusable_format_not_correlated: failures=%d completed=%t streams=%d", len(status.ResolutionFailures), completed, len(status.Streams))
	}
	failure := status.ResolutionFailures[0]
	if failure.Target != entry.deviceIP || failure.AttemptID != entry.attemptID || failure.Code != "resolution_unsupported" {
		t.Fatalf("hevc_unusable_format_wrong_failure: %+v", failure)
	}
	encoded, err := json.Marshal(status)
	if err != nil {
		t.Fatal(err)
	}
	fmt.Printf("TRACE_JSON={\"trace\":\"hevc_unusable_format_refused\",\"attempt_id\":%q,\"status\":%s,\"completed\":%t}\n", entry.attemptID, encoded, completed)
}
'''

_RESOLUTION_CLIENT_TESTS = r'''
func TestResolutionClientRequestEnvelopes(t *testing.T) {
	Sent = nil
	client := New("unused")
	enabled, volume := true, 30
	maximum := airplay.VideoSize{Width: 1920, Height: 1080}
	if _, err := client.ConnectWithOptions("192.0.2.10", 0, "credential-canary", &enabled, &volume, &maximum, "A"); err != nil {
		t.Fatal(err)
	}
	maximum.Width = 1280
	if _, err := client.DisconnectAttempt("192.0.2.10", "A", true); err != nil {
		t.Fatal(err)
	}
	want := []string{
		"{\"cmd\":\"connect\",\"target\":\"192.0.2.10\",\"pin\":\"credential-canary\",\"audio\":true,\"volume\":30,\"max_resolution\":{\"width\":1920,\"height\":1080},\"attempt_id\":\"A\"}\n",
		"{\"cmd\":\"disconnect\",\"target\":\"192.0.2.10\",\"attempt_id\":\"A\",\"resolution_failure_ack\":true}\n",
	}
	if len(Sent) != len(want) {
		t.Fatal(Sent)
	}
	for index, wire := range Sent {
		if !bytes.Equal(wire, []byte(want[index])) {
			t.Fatalf("wire %s != %s", wire, want[index])
		}
	}
	fmt.Println("TRACE_JSON={\"trace\":\"resolution_client_envelopes\"}")
}
'''
