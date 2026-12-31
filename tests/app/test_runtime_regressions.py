from __future__ import annotations

import asyncio
from dataclasses import fields, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from airplay_linux import app
from airplay_linux.app import parse_args
from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.records import SavedReceiver
from airplay_linux.domain.resources import (
    Err, ErrorCode, MirrorVideoPolicy, Mode, Ok, Size, StartRequest,
)
from airplay_linux.policy.capabilities import EnvironmentProbe
from airplay_linux.process.daemon_registry import DaemonRegistry
from airplay_linux.runtime import RuntimeConfig, build_runtime
from airplay_linux.session import Route
from airplay_linux.session.shutdown import ShutdownCoordinator
from airplay_linux.session.testing import SessionRig


def _config(tmp_path: Path, *, live: bool = False) -> RuntimeConfig:
    return RuntimeConfig(
        state_root=tmp_path / "state",
        runtime_root=tmp_path / "runtime",
        live=live,
    )


@pytest.mark.asyncio
async def test_runtime_preserves_the_configured_application_settings_store(tmp_path):
    from airplay_linux.storage import AtomicFiles
    from airplay_linux.storage.application_settings import JsonApplicationSettingsStore

    rig = SessionRig()
    store = JsonApplicationSettingsStore(AtomicFiles(tmp_path / "state"))
    config = RuntimeConfig(
        state_root=tmp_path / "state",
        runtime_root=tmp_path / "runtime",
        live=False,
        application_settings_store=store,
    )

    result = await build_runtime(config, {"deps": rig.deps})

    assert isinstance(result, Ok)
    runtime = result.value
    assert runtime.application_settings_store is store
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_runtime_config_installs_mirror_policy_in_all_dependency_branches(tmp_path, monkeypatch):
    from airplay_linux import runtime as composition
    from airplay_linux.domain.ports import CommandOutput
    from airplay_linux.testing.adapters import FakeProcess

    class NoBackendProcess(FakeProcess):
        def __init__(self):
            super().__init__()
            self.calls = []

        async def run(self, spec, timeout, stdin=None):
            self.calls.append((spec, timeout, stdin))
            return Ok(value=CommandOutput(exit_code=1, stdout=b"", stderr=b""))

    rig = SessionRig()
    policy = MirrorVideoPolicy(max_size=Size(width=1920, height=1080))
    config = RuntimeConfig(
        state_root=tmp_path / "injected-state", runtime_root=tmp_path / "injected-run", live=False,
        mirror_video_policy=policy,
    )
    injected = await build_runtime(config, {"deps": replace(
        rig.deps, mirror_video_policy=MirrorVideoPolicy(max_size=Size(width=1280, height=720)),
    )})
    assert isinstance(injected, Ok)
    injected_runtime = injected.value
    assert injected_runtime.deps.mirror_video_policy == policy
    assert injected_runtime.manager.deps is injected_runtime.deps
    assert injected_runtime.startup_recovery.deps is injected_runtime.deps
    assert injected_runtime.persistence.manager is injected_runtime.manager

    async def unavailable_backend(_process):
        return Err(error=diagnostic(ErrorCode.dependency_missing))

    async def checked_environment(_probe):
        return rig.deps.capabilities()

    monkeypatch.setattr(composition, "probe_backend", unavailable_backend)
    monkeypatch.setattr(EnvironmentProbe, "check", checked_environment)
    process = NoBackendProcess()
    production = await build_runtime(config, {"process": process})
    assert isinstance(production, Ok)
    production_runtime = production.value
    assert production_runtime.deps.mirror_video_policy == policy
    assert production_runtime.manager.deps is production_runtime.deps
    assert production_runtime.startup_recovery.deps is production_runtime.deps
    assert production_runtime.persistence.manager is production_runtime.manager
    assert process.calls == []
    assert process.spawned == []
    assert process.terminated == []
    await injected_runtime.shutdown()
    await production_runtime.shutdown()


def test_mirror_video_policy_never_enters_start_request_or_preferences():
    assert "mirror_video_policy" not in {field.name for field in fields(StartRequest)}
    assert "mirror_video_size" not in {field.name for field in fields(StartRequest)}
    assert "mirror_video_policy" not in {field.name for field in fields(SavedReceiver)}
    assert "mirror_video_size" not in {field.name for field in fields(SavedReceiver)}
    with pytest.raises(TypeError):
        StartRequest(mode=Mode.MIRROR, mirror_video_policy=MirrorVideoPolicy())


@pytest.mark.parametrize("command", [[], ["--diagnostics"], ["--check-environment"]])
def test_invalid_mirror_max_resolution_exits_before_runtime_boundaries(
    command, monkeypatch, capsys,
):
    from airplay_linux.process.instance import InstanceGuard
    from airplay_linux.process.linux import LinuxProcessRunner

    def unexpected(*args, **kwargs):
        pytest.fail("invalid Mirror maximum reached a runtime boundary")

    monkeypatch.setattr(app, "_roots", unexpected)
    monkeypatch.setattr(app, "_run_guarded", unexpected)
    monkeypatch.setattr(app, "build_runtime", unexpected)
    monkeypatch.setattr(InstanceGuard, "acquire", unexpected)
    monkeypatch.setattr(LinuxProcessRunner, "run", unexpected)
    monkeypatch.setattr(LinuxProcessRunner, "spawn", unexpected)
    monkeypatch.setattr(EnvironmentProbe, "from_environment", unexpected)

    with pytest.raises(SystemExit) as raised:
        app.main([*command, "--mirror-max-resolution", "1921x1080"])
    assert raised.value.code == 2
    assert "mirror maximum resolution must be WIDTHxHEIGHT with even dimensions from 2 to 16384" in capsys.readouterr().err


@pytest.mark.parametrize("command", ["--diagnostics", "--check-environment"])
def test_read_only_commands_accept_mirror_max_resolution_without_starting_sessions(
    command, monkeypatch, capsys,
):
    from airplay_linux.process.instance import InstanceGuard
    from airplay_linux.process.linux import LinuxProcessRunner

    def unexpected(*args, **kwargs):
        pytest.fail("read-only command reached session startup")

    async def checked_environment(_probe):
        return "checked environment"

    monkeypatch.setattr(app, "_roots", unexpected)
    monkeypatch.setattr(app, "_run_guarded", unexpected)
    monkeypatch.setattr(app, "build_runtime", unexpected)
    monkeypatch.setattr(InstanceGuard, "acquire", unexpected)
    monkeypatch.setattr(LinuxProcessRunner, "run", unexpected)
    monkeypatch.setattr(LinuxProcessRunner, "spawn", unexpected)
    monkeypatch.setattr(EnvironmentProbe, "check", checked_environment)

    argv = [command, "--mirror-max-resolution", "1920x1080"]
    assert parse_args(argv).mirror_max_resolution == MirrorVideoPolicy(
        max_size=Size(width=1920, height=1080),
    )
    assert app.main(argv) == 0
    assert capsys.readouterr().out


@pytest.mark.asyncio
async def test_runtime_builds_real_adapters_without_dependency_override(tmp_path: Path) -> None:
    result = await build_runtime(_config(tmp_path))

    assert isinstance(result, Ok)
    runtime = result.value

    from airplay_linux.capture.physical import PhysicalCaptureProvider
    from airplay_linux.discovery.zeroconf_adapter import ZeroconfDiscovery
    from airplay_linux.process.daemon_registry import DaemonRegistry
    from airplay_linux.transport.doubletake import DoubleTakeTransport

    assert isinstance(runtime.deps.transport, DoubleTakeTransport)
    assert isinstance(runtime.deps.capture, PhysicalCaptureProvider)
    assert isinstance(runtime.deps.discovery, ZeroconfDiscovery)
    assert isinstance(runtime.registry, DaemonRegistry)
    assert runtime.gated_capabilities
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_runtime_live_build_wires_production_presenter_and_dialog_factory(tmp_path: Path) -> None:
    pytest.importorskip("PySide6")

    result = await build_runtime(_config(tmp_path, live=True))

    assert isinstance(result, Ok)
    runtime = result.value
    from airplay_linux.ui.presenter import Presenter, QtDialogFactory

    assert isinstance(runtime.presenter, Presenter)
    assert isinstance(runtime.dialogs, QtDialogFactory)
    assert runtime.presenter._settings_store is runtime.application_settings_store
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_runtime_start_and_diagnostics_are_public_lifecycle_operations(tmp_path: Path) -> None:
    rig = SessionRig()
    result = await build_runtime(
        _config(tmp_path),
        {"deps": rig.deps, "capabilities": rig.deps.capabilities},
    )
    assert isinstance(result, Ok)
    runtime = result.value

    started = await runtime.start()

    assert isinstance(started, Ok)
    assert rig.discovery.started
    assert runtime.diagnostics() == rig.deps.capabilities()
    await runtime.shutdown()


@pytest.mark.asyncio
async def test_shutdown_is_one_transaction_and_replays_the_same_failure(tmp_path: Path) -> None:
    rig = SessionRig()
    result = await build_runtime(_config(tmp_path), {"deps": rig.deps})
    assert isinstance(result, Ok)
    runtime = result.value
    failure = Err(error=diagnostic(ErrorCode.trust_cleanup_required))
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def failing_shutdown() -> Err:
        nonlocal calls
        calls += 1
        entered.set()
        await release.wait()
        return failure

    runtime._shutdown_hook = failing_shutdown
    first_task = asyncio.create_task(runtime.shutdown())
    await entered.wait()
    second_task = asyncio.create_task(runtime.shutdown())
    await asyncio.sleep(0)
    release.set()
    first, second = await asyncio.gather(first_task, second_task)

    assert calls == 1
    assert first is failure
    assert second is failure


@pytest.mark.asyncio
async def test_shutdown_preserves_manager_typed_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = SessionRig()
    result = await build_runtime(_config(tmp_path), {"deps": rig.deps})
    assert isinstance(result, Ok)
    runtime = result.value
    failure = Err(error=diagnostic(ErrorCode.trust_cleanup_required))

    async def shutdown() -> Err:
        return failure

    monkeypatch.setattr(runtime.manager, "shutdown", shutdown)

    outcome = await runtime.shutdown()

    assert outcome is failure
    assert outcome.error.code is ErrorCode.trust_cleanup_required


@pytest.mark.asyncio
async def test_individual_adapter_override_rebuilds_manager_deps(tmp_path: Path) -> None:
    rig = SessionRig()
    replacement = object()
    result = await build_runtime(
        _config(tmp_path),
        {"deps": rig.deps, "capture": replacement},
    )

    assert isinstance(result, Ok)
    deps = result.value.manager.deps
    assert deps is not rig.deps
    assert deps.capture is replacement
    assert deps.transport is rig.deps.transport
    await result.value.shutdown()


@pytest.mark.asyncio
async def test_individual_adapter_override_requires_dependency_bundle(tmp_path: Path) -> None:
    with pytest.raises(TypeError, match="deps"):
        await build_runtime(_config(tmp_path), {"capture": object()})


@pytest.mark.asyncio
async def test_shutdown_coordinator_rejects_recovery_route_collision() -> None:
    rig = SessionRig()
    existing = lambda *_args: True
    rig.manager.handlers[Route.recovery] = existing

    with pytest.raises((RuntimeError, ValueError), match="recovery"):
        ShutdownCoordinator(
            rig.manager,
            rig.deps,
            object(),
            object(),
            deadline_seconds=15,
        )



def test_check_environment_awaits_real_probe(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    seen: dict[str, Any] = {}

    class Probe:
        async def check(self) -> object:
            seen["checked"] = True
            return "report"

    def from_environment(cls: type[EnvironmentProbe], **kwargs: Any) -> Probe:
        seen.update(kwargs)
        return Probe()

    monkeypatch.setattr(EnvironmentProbe, "from_environment", classmethod(from_environment))

    status = app.main(["--check-environment"])

    assert status == 0
    assert seen["checked"] is True
    assert "process" in seen
    assert "helper" in seen
    assert "coroutine" not in capsys.readouterr().out


def test_run_starts_runtime_and_returns_nonzero_on_shutdown_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    calls: list[str] = []
    failure = Err(error=diagnostic(ErrorCode.cleanup_timeout))

    class RuntimeStub:
        gated_capabilities: dict[str, str] = {}

        async def start(self) -> Ok:
            calls.append("start")
            return Ok(value=None)

        async def shutdown(self) -> Err:
            calls.append("shutdown")
            return failure

    async def build(_config: RuntimeConfig) -> Ok:
        return Ok(value=RuntimeStub())

    monkeypatch.setattr(app, "build_runtime", build)

    status = asyncio.run(app._run(_config(tmp_path)))

    assert status != 0
    assert calls == ["start", "shutdown"]


@pytest.mark.asyncio
async def test_shutdown_coordinator_is_bound_to_runtime_shutdown(tmp_path: Path) -> None:
    rig = SessionRig()
    result = await build_runtime(_config(tmp_path), {"deps": rig.deps})
    assert isinstance(result, Ok)
    runtime = result.value

    assert isinstance(runtime.shutdown_coordinator, ShutdownCoordinator)
    await runtime.shutdown()
