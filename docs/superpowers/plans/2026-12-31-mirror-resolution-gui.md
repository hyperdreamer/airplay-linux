# GUI Mirror Maximum Resolution Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use the deterministic
> subagent-driven-development controller to implement this plan task-by-task.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let users save the instance-wide Mirror maximum resolution in the dashboard and use it on the next application launch.

**Architecture:** Add a versioned application-settings file under the existing state root, published through `AtomicFiles`. Resolve the startup policy with explicit CLI input taking priority over the saved setting, and pass the settings store to the live presenter. Add a native Settings dialog that validates and saves Automatic or a custom even size, leaving the dialog open on write failure and displaying a restart notice after success.

**Tech Stack:** Python 3.12, PySide6, argparse, pytest, pytest-qt, and the existing `AtomicFiles` storage boundary.

## Global Constraints

- Keep `--mirror-max-resolution WIDTHxHEIGHT` and its existing validation.
- Each configured maximum dimension is even and between 2 and 16384 pixels.
- One app-wide Mirror policy applies to all receivers and sessions in a runtime.
- An explicit CLI maximum takes priority over the saved GUI value.
- A GUI change takes effect on the next launch.
- Do not add the Mirror maximum to per-receiver preferences or session records.
- Add no runtime dependencies.

## Task 1: Add durable application settings storage

**Implementer tier:** Advanced

**Files:**

- Create: `src/airplay_linux/storage/application_settings.py`
- Modify: `src/airplay_linux/storage/__init__.py:1-80`
- Test: `tests/storage/test_application_settings.py`

**Interfaces:**

- Consumes: `AtomicFiles`, `StorageError`, `Err`, `Ok`, `Result`, `ErrorCode`, `diagnostic`, `MirrorVideoPolicy`, and `Size` from the existing storage, diagnostics, and domain modules.
- Produces: frozen `ApplicationSettings(schema_version: int = 1, mirror_max_resolution: Size | None = None)` and `JsonApplicationSettingsStore(files: AtomicFiles)` with synchronous `load() -> Result[ApplicationSettings]` and `save(settings: ApplicationSettings) -> Result[None]` methods.
- The durable filename is `application-settings.json`. Its exact version-1 shape is `{"schema_version":1,"mirror_max_resolution":null}` or `{"schema_version":1,"mirror_max_resolution":{"width":1920,"height":1080}}`.
- Missing settings load as `Ok(ApplicationSettings())`. Invalid JSON, schema, fields, integer types, or size values return `Err(error=diagnostic(ErrorCode.invalid_input))`. Atomic storage failures return `Err(error=diagnostic(ErrorCode.persistence_failed))`.

- [ ] **Step 1: Write the failing tests**

```python
import json

import pytest

from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.resources import Err, ErrorCode, Ok, Size
from airplay_linux.storage import AtomicFiles, StorageError
from airplay_linux.storage.application_settings import (
    ApplicationSettings,
    JsonApplicationSettingsStore,
)


def test_application_settings_missing_file_defaults_to_automatic(tmp_path):
    store = JsonApplicationSettingsStore(AtomicFiles(tmp_path))

    assert store.load() == Ok(value=ApplicationSettings())


def test_application_settings_round_trip_uses_exact_versioned_document(tmp_path):
    files = AtomicFiles(tmp_path)
    store = JsonApplicationSettingsStore(files)
    settings = ApplicationSettings(
        mirror_max_resolution=Size(width=1920, height=1080),
    )

    assert store.save(settings) == Ok(value=None)
    assert files.read("application-settings.json") == (
        b'{"mirror_max_resolution":{"height":1080,"width":1920},"schema_version":1}'
    )
    assert store.load() == Ok(value=settings)


@pytest.mark.parametrize("document", [
    b"not json",
    b'{"schema_version":2,"mirror_max_resolution":null}',
    b'{"schema_version":1,"mirror_max_resolution":null,"extra":true}',
    b'{"schema_version":1,"mirror_max_resolution":{"width":1921,"height":1080}}',
    b'{"schema_version":1,"mirror_max_resolution":{"width":true,"height":1080}}',
])
def test_application_settings_rejects_invalid_documents(tmp_path, document):
    files = AtomicFiles(tmp_path)
    files.write("application-settings.json", document)
    store = JsonApplicationSettingsStore(files)

    assert store.load() == Err(error=diagnostic(ErrorCode.invalid_input))


def test_application_settings_maps_atomic_failures_to_persistence_error(
    tmp_path, monkeypatch,
):
    files = AtomicFiles(tmp_path)
    store = JsonApplicationSettingsStore(files)

    def fail_write(_self, _relative, _payload):
        raise StorageError("write")

    def fail_read(_self, _relative):
        raise StorageError("read")

    monkeypatch.setattr(AtomicFiles, "write", fail_write)
    assert store.save(ApplicationSettings()) == Err(
        error=diagnostic(ErrorCode.persistence_failed),
    )
    monkeypatch.setattr(AtomicFiles, "read", fail_read)
    assert store.load() == Err(error=diagnostic(ErrorCode.persistence_failed))
```

- [ ] **Step 2: Run the storage tests and confirm they fail**

Run: `pytest -q tests/storage/test_application_settings.py`
Expected: FAIL because `application_settings.py` and its store do not exist.

- [ ] **Step 3: Implement the value and store**

Create `ApplicationSettings` as a frozen keyword-only dataclass. Reject schema versions other than the exact integer `1`; validate a non-`None` maximum by constructing `MirrorVideoPolicy(max_size=self.mirror_max_resolution)`. Encode JSON with sorted keys, compact separators, ASCII output, and `allow_nan=False`. Decode only a top-level object with exactly `schema_version` and `mirror_max_resolution`. For a non-null size require exactly `width` and `height`, and require `type(value) is int` for both axes so JSON booleans are refused. Construct `Size` and `MirrorVideoPolicy` inside the decoder so the existing bounds and even-dimension rules remain authoritative. Use `AtomicFiles.read` and `AtomicFiles.write` for all file access and map only to the fixed diagnostics named in the interface.

```python
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from airplay_linux.diagnostics import diagnostic
from airplay_linux.domain.resources import (
    Err,
    ErrorCode,
    MirrorVideoPolicy,
    Ok,
    Result,
    Size,
)

from .atomic import AtomicFiles, StorageError

APPLICATION_SETTINGS_NAME = "application-settings.json"
APPLICATION_SETTINGS_VERSION = 1


def _invalid_settings() -> Err:
    return Err(error=diagnostic(ErrorCode.invalid_input))


def _storage_failure() -> Err:
    return Err(error=diagnostic(ErrorCode.persistence_failed))


@dataclass(frozen=True, kw_only=True)
class ApplicationSettings:
    schema_version: int = APPLICATION_SETTINGS_VERSION
    mirror_max_resolution: Size | None = None

    def __post_init__(self) -> None:
        if type(self.schema_version) is not int or self.schema_version != APPLICATION_SETTINGS_VERSION:
            raise ValueError("unsupported application settings version")
        if self.mirror_max_resolution is not None:
            MirrorVideoPolicy(max_size=self.mirror_max_resolution)


class JsonApplicationSettingsStore:
    def __init__(self, files: AtomicFiles) -> None:
        self._files = files

    def load(self) -> Result[ApplicationSettings]:
        try:
            payload = self._files.read(APPLICATION_SETTINGS_NAME)
        except StorageError:
            return _storage_failure()
        if payload is None:
            return Ok(value=ApplicationSettings())
        try:
            document: Any = json.loads(payload.decode("utf-8"))
            if type(document) is not dict or set(document) != {
                "schema_version", "mirror_max_resolution",
            }:
                return _invalid_settings()
            version = document["schema_version"]
            if type(version) is not int or version != APPLICATION_SETTINGS_VERSION:
                return _invalid_settings()
            raw_size = document["mirror_max_resolution"]
            size = None
            if raw_size is not None:
                if type(raw_size) is not dict or set(raw_size) != {"width", "height"}:
                    return _invalid_settings()
                width, height = raw_size["width"], raw_size["height"]
                if type(width) is not int or type(height) is not int:
                    return _invalid_settings()
                size = Size(width=width, height=height)
                MirrorVideoPolicy(max_size=size)
            return Ok(value=ApplicationSettings(
                schema_version=version, mirror_max_resolution=size,
            ))
        except (UnicodeDecodeError, json.JSONDecodeError, TypeError, ValueError, RecursionError):
            return _invalid_settings()

    def save(self, settings: ApplicationSettings) -> Result[None]:
        if type(settings) is not ApplicationSettings:
            return _invalid_settings()
        size = settings.mirror_max_resolution
        document = {
            "schema_version": settings.schema_version,
            "mirror_max_resolution": (
                None if size is None else {"width": size.width, "height": size.height}
            ),
        }
        try:
            payload = json.dumps(
                document, ensure_ascii=True, allow_nan=False,
                sort_keys=True, separators=(",", ":"),
            ).encode("ascii")
            self._files.write(APPLICATION_SETTINGS_NAME, payload)
        except (StorageError, TypeError, ValueError):
            return _storage_failure()
        return Ok(value=None)
```

Export both names from `airplay_linux.storage` and add them to `__all__`.

- [ ] **Step 4: Run the storage tests and confirm they pass**

Run: `pytest -q tests/storage/test_application_settings.py`
Expected: PASS, including missing-file, exact-byte round trip, malformed-record, and atomic-failure cases.

- [ ] **Step 5: Commit**

```bash
git add src/airplay_linux/storage/application_settings.py src/airplay_linux/storage/__init__.py tests/storage/test_application_settings.py
git commit -m "feat(storage): persist application settings"
```

## Task 2: Resolve CLI and saved settings at startup

**Implementer tier:** Advanced

**Files:**

- Modify: `src/airplay_linux/app.py:15-93`
- Modify: `src/airplay_linux/runtime.py:273-290`
- Modify: `src/airplay_linux/runtime.py:756-778`
- Modify: `src/airplay_linux/runtime.py:856-889`
- Modify: `src/airplay_linux/runtime.py:892-961`
- Modify: `src/airplay_linux/ui/presenter.py:303-385`
- Test: `tests/app/test_composition.py:18-90`
- Test: `tests/app/test_runtime_regressions.py:35-90`
- Test: `tests/app/test_runtime_regressions.py:151-185`

**Interfaces:**

- Consumes: `JsonApplicationSettingsStore(files).load()` and `save(settings)` from Task 1.
- Produces: optional `RuntimeConfig.application_settings_store: JsonApplicationSettingsStore | None`; `Runtime.application_settings_store: JsonApplicationSettingsStore`; and startup resolution where an explicit CLI policy wins, otherwise a valid saved `mirror_max_resolution` is used, otherwise `MirrorVideoPolicy()` is used.
- `_roots(args)` creates the settings store using the same resolved state root as `RuntimeConfig.state_root` and passes that store into the config.
- `build_runtime` creates a store under `config.state_root` when a caller did not supply one, and the live presenter receives the store created for that runtime.

- [ ] **Step 1: Write the failing startup-precedence tests**

Change the omitted `--mirror-max-resolution` parse expectation in `tests/app/test_composition.py` to `None`, then add these cases:

```python
def test_roots_uses_saved_mirror_maximum_when_cli_option_is_omitted(tmp_path):
    from airplay_linux.storage import AtomicFiles
    from airplay_linux.storage.application_settings import (
        ApplicationSettings,
        JsonApplicationSettingsStore,
    )

    state = tmp_path / "state"
    saved_store = JsonApplicationSettingsStore(AtomicFiles(state))
    saved = ApplicationSettings(mirror_max_resolution=Size(width=1920, height=1080))
    assert saved_store.save(saved) == Ok(value=None)

    args = parse_args(["--state-root", str(state), "--runtime-root", str(tmp_path / "run")])
    config = _roots(args)

    assert config.mirror_video_policy == MirrorVideoPolicy(max_size=saved.mirror_max_resolution)
    assert config.application_settings_store is not None


def test_explicit_cli_policy_overrides_saved_mirror_maximum(tmp_path):
    from airplay_linux.storage import AtomicFiles
    from airplay_linux.storage.application_settings import (
        ApplicationSettings,
        JsonApplicationSettingsStore,
    )

    state = tmp_path / "state"
    saved_store = JsonApplicationSettingsStore(AtomicFiles(state))
    assert saved_store.save(ApplicationSettings(
        mirror_max_resolution=Size(width=1920, height=1080),
    )) == Ok(value=None)

    args = parse_args([
        "--mirror-max-resolution", "1280x720",
        "--state-root", str(state), "--runtime-root", str(tmp_path / "run"),
    ])

    assert _roots(args).mirror_video_policy == MirrorVideoPolicy(
        max_size=Size(width=1280, height=720),
    )
```

Add a malformed saved-file case that writes `b"invalid"`, calls `_roots` with no CLI maximum, asserts Automatic policy, and asserts stderr contains a fixed warning that saved settings could not be read. Add a state-root case asserting two roots use independent settings files.

- [ ] **Step 2: Run the application composition tests and confirm they fail**

Run: `pytest -q tests/app/test_composition.py`
Expected: FAIL because omission currently produces an Automatic policy directly and `_roots` does not read saved settings.

- [ ] **Step 3: Add the optional CLI value and resolve settings in `_roots`**

Set `parse_args`'s `mirror_max_resolution` default to `None`. Import `AtomicFiles` and `JsonApplicationSettingsStore`. In `_roots`, resolve `state_root`, load through a store rooted there, and use the loaded GUI value only when the CLI value is `None`. Print one fixed warning to stderr for an invalid or unreadable file, then use Automatic unless a CLI value was supplied. Add the store to `RuntimeConfig`. Do not call `_roots` from either read-only command path.

```python
parser.add_argument(
    "--mirror-max-resolution",
    dest="mirror_max_resolution",
    type=_parse_mirror_max_resolution,
    default=None,
    help=(
        "maximum encoded Mirror canvas WIDTHxHEIGHT for every Mirror session in this "
        "instance (default: saved GUI setting or receiver negotiation)"
    ),
)


def _roots(args: argparse.Namespace) -> RuntimeConfig:
    from pathlib import Path

    state = Path(args.state_root) if args.state_root else _default_state_root()
    runtime = Path(args.runtime_root) if args.runtime_root else _default_runtime_root()
    settings_store = JsonApplicationSettingsStore(AtomicFiles(state))
    loaded = settings_store.load()
    if isinstance(loaded, Err):
        print(
            "Saved application settings could not be read; using the command-line value or automatic sizing.",
            file=sys.stderr,
        )
        policy = (
            args.mirror_max_resolution
            if args.mirror_max_resolution is not None else MirrorVideoPolicy()
        )
    elif args.mirror_max_resolution is not None:
        policy = args.mirror_max_resolution
    else:
        policy = MirrorVideoPolicy(max_size=loaded.value.mirror_max_resolution)
    return RuntimeConfig(
        state_root=state,
        runtime_root=runtime,
        mirror_video_policy=policy,
        application_settings_store=settings_store,
    )
```

- [ ] **Step 4: Run the composition tests and confirm they pass**

Run: `pytest -q tests/app/test_composition.py`
Expected: PASS, including the existing CLI syntax and dimension-validation cases.

- [ ] **Step 5: Carry the same settings store through runtime composition**

Add the optional store to `RuntimeConfig` and validate that a supplied value is exactly `JsonApplicationSettingsStore`. Add a non-optional store field to `Runtime`. Before the existing dependency branches in `build_runtime`, choose the configured store or construct one under `config.state_root`. Return that store on `Runtime`, then pass the runtime field into the production `Presenter` call.

```python
@dataclass(frozen=True, kw_only=True)
class RuntimeConfig:
    state_root: Path
    runtime_root: Path
    live: bool = True
    mirror_video_policy: MirrorVideoPolicy = MirrorVideoPolicy()
    application_settings_store: JsonApplicationSettingsStore | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "state_root", _absolute("state_root", self.state_root))
        object.__setattr__(self, "runtime_root", _absolute("runtime_root", self.runtime_root))
        if type(self.live) is not bool:
            raise TypeError("live must be a bool")
        if type(self.mirror_video_policy) is not MirrorVideoPolicy:
            raise TypeError("mirror_video_policy must be a MirrorVideoPolicy")
        if (
            self.application_settings_store is not None
            and type(self.application_settings_store) is not JsonApplicationSettingsStore
        ):
            raise TypeError("application_settings_store must be a JsonApplicationSettingsStore")
```

Keep the existing `_absolute` helper and import `AtomicFiles` and `JsonApplicationSettingsStore` from `airplay_linux.storage`. In `build_runtime`, insert this before the dependency override branch:

```python
settings_store = config.application_settings_store
if settings_store is None:
    settings_store = JsonApplicationSettingsStore(AtomicFiles(config.state_root))
```

Add `application_settings_store=settings_store` to the `Runtime(...)` constructor and add `settings_store=runtime.application_settings_store` to the `Presenter(...)` call in `_build_live_presenter`. Add an optional keyword-only `settings_store: JsonApplicationSettingsStore | None = None` parameter to `Presenter`, validate its exact type when supplied, and retain it as `self._settings_store`. Leave the Settings button disabled until Task 3 connects the UI flow.

```python
from airplay_linux.storage import JsonApplicationSettingsStore


class Presenter:
    def __init__(
        self,
        window: MainWindow,
        manager: ManagerPort,
        discovery: DiscoveryPort,
        capture: CapturePort,
        receivers: ReceiverStore,
        capabilities: Callable[[], CapabilityReport],
        activity: Any,
        ownerships: OwnershipStore,
        dialogs: DialogFactory,
        request_shutdown: Callable[[], Awaitable[Result[None]]],
        *,
        refresh_capabilities: Callable[[], Awaitable[Any]] | None = None,
        screencast: Any | None = None,
        credential_recovery: Any | None = None,
        settings_store: JsonApplicationSettingsStore | None = None,
    ) -> None:
        if settings_store is not None and type(settings_store) is not JsonApplicationSettingsStore:
            raise TypeError("settings_store must be a JsonApplicationSettingsStore")
        self._settings_store = settings_store
```

Keep the current constructor validation and assignments around these lines. The optional store does not enable the GUI until Task 3 connects the settings interaction.

- [ ] **Step 6: Add runtime propagation tests and run focused checks**

Extend `test_runtime_live_build_wires_production_presenter_and_dialog_factory` with `assert runtime.presenter._settings_store is runtime.application_settings_store`. Add this test for the non-live injected composition branch:

```python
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
```

Run:

```bash
pytest -q tests/app/test_composition.py tests/app/test_runtime_regressions.py
```

Expected: PASS, including saved-setting precedence, state-root isolation, fallback warning, and runtime-to-presenter store identity.

- [ ] **Step 7: Commit**

```bash
git add src/airplay_linux/app.py src/airplay_linux/runtime.py tests/app/test_composition.py tests/app/test_runtime_regressions.py
git commit -m "feat(app): load saved Mirror maximum at startup"
```

## Task 3: Add the GUI settings dialog and restart notice

**Implementer tier:** Advanced

**Files:**

- Modify: `src/airplay_linux/ui/dialogs.py:1-80`
- Modify: `src/airplay_linux/ui/dialogs.py:549-620`
- Modify: `src/airplay_linux/ui/window.py:205-295`
- Modify: `src/airplay_linux/ui/window.py:538-561`
- Modify: `src/airplay_linux/ui/window.py:590-630`
- Modify: `src/airplay_linux/ui/presenter.py:107-156`
- Modify: `src/airplay_linux/ui/presenter.py:303-520`
- Test: `tests/ui/test_dashboard_widgets.py:1-80`
- Test: `tests/ui/test_dashboard_widgets.py:1119-1143`
- Test: `tests/ui/test_presenter.py:343-500`
- Modify: `README.md:20-37`

**Interfaces:**

- Consumes: `JsonApplicationSettingsStore.load() -> Result[ApplicationSettings]` and `save(settings: ApplicationSettings) -> Result[None]` from Task 1; `Runtime.application_settings_store` from Task 2.
- Produces: `MainWindow.settings_requested: Signal()`; `MainWindow.set_settings_enabled(enabled: bool) -> None`; `MainWindow.show_mirror_settings_saved(maximum: Size | None) -> None`; and `MirrorResolutionSettingsDialog(mirror_max_resolution: Size | None, parent: QWidget | None = None)`.
- The dialog emits `save_requested(Size | None)` only after validating custom values through `MirrorVideoPolicy`. A failed store write leaves the dialog visible and displays its fixed diagnostic message. A successful write accepts the dialog and shows a dashboard notice with the saved value and restart requirement.

- [ ] **Step 1: Write the failing widget and presenter tests**

In `tests/ui/test_dashboard_widgets.py`, import `QRadioButton` and `QSpinBox`. Add the two dialog tests below, add an assertion that `HD` displays width `1920` and height `1080`, and add a MainWindow test that Settings emits one request and its restart notice remains visible after a pane render.

```python
def test_mirror_resolution_settings_dialog_saves_automatic(qtbot):
    dialog = MirrorResolutionSettingsDialog(HD)
    qtbot.addWidget(dialog)
    saved = []
    dialog.save_requested.connect(saved.append)

    dialog.findChild(QRadioButton, "automaticResolutionRadio").click()
    dialog.findChild(QPushButton, "saveSettingsButton").click()

    assert saved == [None]


def test_mirror_resolution_settings_dialog_rejects_odd_custom_width(qtbot):
    dialog = MirrorResolutionSettingsDialog(None)
    qtbot.addWidget(dialog)
    saved = []
    dialog.save_requested.connect(saved.append)
    dialog.findChild(QRadioButton, "customResolutionRadio").click()
    dialog.findChild(QSpinBox, "maximumWidthSpinBox").setValue(1921)
    dialog.show()

    dialog.findChild(QPushButton, "saveSettingsButton").click()

    assert saved == []
    assert dialog.isVisible()
    error = dialog.findChild(QLabel, "settingsErrorLabel")
    assert error.isVisible()
    assert "even" in error.text()
```

Also add this MainWindow test, which proves the app-level notice survives receiver projection renders:

```python
def test_settings_button_and_restart_notice_are_application_level(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    requested = []
    window.settings_requested.connect(lambda: requested.append(True))
    window.set_settings_enabled(True)

    window.findChild(QPushButton, "settingsButton").click()
    window.show_mirror_settings_saved(HD)
    window.render_selected(pane())

    assert requested == [True]
    notice = window.findChild(QLabel, "mirrorSettingsNotice")
    assert notice.isVisibleTo(window)
    assert "1920 × 1080" in notice.text()
    assert "restart" in notice.text().lower()
```

In `tests/ui/test_presenter.py`, import `QLabel` from `PySide6.QtWidgets` and `ApplicationSettings` from `airplay_linux.storage`. The file already imports `diagnostic`, `Err`, `ErrorCode`, and `Ok`. Add a `MemoryApplicationSettingsStore` whose `load` returns its current `ApplicationSettings`, and whose `save` either returns `Err(diagnostic(ErrorCode.persistence_failed))` when `fail_save` is true or records the value and returns `Ok(None)`. Pass it as `settings_store` from `PresenterRig`. Add this helper and test:

```python
class MemoryApplicationSettingsStore:
    def __init__(self):
        self.settings = ApplicationSettings()
        self.fail_save = False

    def load(self):
        return Ok(value=self.settings)

    def save(self, settings):
        if self.fail_save:
            return Err(error=diagnostic(ErrorCode.persistence_failed))
        self.settings = settings
        return Ok(value=None)


async def test_settings_save_failure_keeps_dialog_open_then_success_shows_restart_notice(
    rig: PresenterRig,
) -> None:
    await started(rig)
    rig.window.findChild(QPushButton, "settingsButton").click()
    await rig.settle()
    dialog = rig.presenter._settings_dialog
    assert dialog is not None

    rig.settings_store.fail_save = True
    dialog.save_requested.emit(HD)
    assert dialog.isVisible()
    assert dialog.findChild(QLabel, "settingsErrorLabel").isVisible()

    rig.settings_store.fail_save = False
    dialog.save_requested.emit(HD)
    assert rig.settings_store.settings.mirror_max_resolution == HD
    assert rig.window.findChild(QLabel, "mirrorSettingsNotice").isVisibleTo(rig.window)
```

Ensure `PresenterRig` passes `settings_store=self.settings_store` to `Presenter`.

- [ ] **Step 2: Run the widget and presenter tests and confirm they fail**

Run: `QT_QPA_PLATFORM=offscreen pytest -q tests/ui/test_dashboard_widgets.py tests/ui/test_presenter.py -k 'mirror_resolution_settings or settings_button or settings_save_failure'`
Expected: FAIL because the dialog, Settings signal, and Presenter store parameter do not exist.

- [ ] **Step 3: Implement the Settings dialog and MainWindow surface**

Add `QButtonGroup`, `QFormLayout`, `QHBoxLayout`, `QLabel`, `QPushButton`, `QRadioButton`, `QSpinBox`, `QVBoxLayout`, and `Signal` imports to `ui/dialogs.py`, and add `MirrorVideoPolicy` to its domain-resource imports. The dialog radio buttons belong to one exclusive group. The custom fields have range 2 through 16384 and step 2, with exact value validation through `Size` and `MirrorVideoPolicy` before the signal emits.

```python
class MirrorResolutionSettingsDialog(QDialog):
    save_requested = Signal(object)

    def __init__(
        self,
        mirror_max_resolution: Size | None,
        parent: QWidget | None = None,
        *,
        load_error: str | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("mirrorResolutionSettingsDialog")
        self.setWindowTitle("Settings")
        self.setModal(True)
        self._automatic = QRadioButton("Automatic", self)
        self._automatic.setObjectName("automaticResolutionRadio")
        self._custom = QRadioButton("Set a maximum", self)
        self._custom.setObjectName("customResolutionRadio")
        self._mode_group = QButtonGroup(self)
        self._mode_group.setExclusive(True)
        self._mode_group.addButton(self._automatic)
        self._mode_group.addButton(self._custom)
        self._width = QSpinBox(self)
        self._width.setObjectName("maximumWidthSpinBox")
        self._height = QSpinBox(self)
        self._height.setObjectName("maximumHeightSpinBox")
        for field in (self._width, self._height):
            field.setRange(2, 16384)
            field.setSingleStep(2)
        self._width.setValue(mirror_max_resolution.width if mirror_max_resolution else 1920)
        self._height.setValue(mirror_max_resolution.height if mirror_max_resolution else 1080)
        self._automatic.setChecked(mirror_max_resolution is None)
        self._custom.setChecked(mirror_max_resolution is not None)
        self._error = QLabel(self)
        self._error.setObjectName("settingsErrorLabel")
        self._error.setWordWrap(True)
        self._error.setVisible(False)
        if load_error:
            self.show_error(load_error)
        self._save = QPushButton("Save", self)
        self._save.setObjectName("saveSettingsButton")
        self._save.clicked.connect(self._request_save)
        self._build_layout()

    def _request_save(self) -> None:
        if self._automatic.isChecked():
            self.save_requested.emit(None)
            return
        try:
            maximum = Size(width=self._width.value(), height=self._height.value())
            MirrorVideoPolicy(max_size=maximum)
        except (TypeError, ValueError):
            self.show_error("Enter even width and height values from 2 to 16384 pixels.")
            return
        self.save_requested.emit(maximum)

    def show_error(self, message: str) -> None:
        self._error.setText(message)
        self._error.setVisible(True)

    def _build_layout(self) -> None:
        layout = QVBoxLayout(self)
        layout.addWidget(self._automatic)
        layout.addWidget(self._custom)
        form = QFormLayout()
        form.addRow("Width", self._width)
        form.addRow("Height", self._height)
        layout.addLayout(form)
        layout.addWidget(QLabel(
            "A changed value takes effect after restarting AirPlay Linux. "
            "An explicit --mirror-max-resolution launch value takes priority.",
            self,
        ))
        layout.addWidget(self._error)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = QPushButton("Cancel", self)
        cancel.setObjectName("cancelSettingsButton")
        cancel.clicked.connect(self.reject)
        buttons.addWidget(cancel)
        buttons.addWidget(self._save)
        layout.addLayout(buttons)
        self._automatic.toggled.connect(self._update_fields)
        self._custom.toggled.connect(self._update_fields)
        self._update_fields()

    def _update_fields(self, *_args: object) -> None:
        enabled = self._custom.isChecked()
        self._width.setEnabled(enabled)
        self._height.setEnabled(enabled)
```

Add `settings_requested = Signal()` to `MainWindow`. Keep Settings disabled until a store is connected and set its tooltip to `Configure the app-wide Mirror maximum resolution`. Connect `self._settings.clicked` to `self.settings_requested.emit` in `_wire`. Insert an initially hidden `QLabel` named `mirrorSettingsNotice` into the central layout before the splitter. Implement these methods:

```python
def set_settings_enabled(self, enabled: bool) -> None:
    if type(enabled) is not bool:
        raise TypeError("enabled must be a bool")
    self._settings.setEnabled(enabled)


def show_mirror_settings_saved(self, maximum: Size | None) -> None:
    if maximum is None:
        value = "Automatic"
    elif type(maximum) is Size:
        value = f"{maximum.width} × {maximum.height}"
    else:
        raise TypeError("maximum must be a Size or None")
    self._settings_notice.setText(
        f"Mirror maximum saved: {value}. Restart AirPlay Linux to apply. "
        "Current streams and reconnects keep their startup policy."
    )
    self._settings_notice.setVisible(True)
```

Keep the application notice separate from the receiver projection notice so every pane re-render preserves it.

- [ ] **Step 4: Run the widget tests and confirm they pass**

Run: `QT_QPA_PLATFORM=offscreen pytest -q tests/ui/test_dashboard_widgets.py -k 'mirror_resolution_settings or settings_button'`
Expected: PASS, including the odd-dimension refusal and notice persistence across pane renders.

- [ ] **Step 5: Connect Presenter to the durable store**

Use the `Presenter.settings_store` field added in Task 2. In `__init__`, call `window.set_settings_enabled(settings_store is not None)`. In `start`, connect the Settings signal. Maintain one optional `_settings_dialog`. Ignore a repeated request while its dialog is visible. Load the stored maximum before opening; if load returns `Err`, pass Automatic plus a fixed `load_error` message. On `save_requested`, save `ApplicationSettings(mirror_max_resolution=maximum)`. On `Err`, call `dialog.show_error(result.error.message)` and leave it open. On `Ok`, accept it and show the restart notice.

```python
def _on_settings_requested(self) -> None:
    store = self._settings_store
    if store is None or self._shutting_down or self._disposed:
        return
    if self._settings_dialog is not None and self._settings_dialog.isVisible():
        return
    loaded = store.load()
    if isinstance(loaded, Ok):
        maximum = loaded.value.mirror_max_resolution
        load_error = None
    else:
        maximum = None
        load_error = (
            "Saved Mirror settings could not be read. Saving a replacement will "
            "replace the unreadable setting."
        )
    dialog = MirrorResolutionSettingsDialog(
        maximum, self._window, load_error=load_error,
    )
    self._settings_dialog = dialog
    dialog.save_requested.connect(
        lambda value, current=dialog: self._save_settings(current, value)
    )
    dialog.finished.connect(
        lambda _result, current=dialog: self._settings_dialog_finished(current)
    )
    dialog.open()


def _save_settings(
    self, dialog: MirrorResolutionSettingsDialog, maximum: Size | None,
) -> None:
    store = self._settings_store
    if store is None:
        dialog.show_error("Application settings are unavailable.")
        return
    result = store.save(ApplicationSettings(
        mirror_max_resolution=maximum,
    ))
    if isinstance(result, Err):
        dialog.show_error(result.error.message)
        return
    dialog.accept()
    self._window.show_mirror_settings_saved(maximum)


def _settings_dialog_finished(self, dialog: MirrorResolutionSettingsDialog) -> None:
    if self._settings_dialog is dialog:
        self._settings_dialog = None
```

Initialize `_settings_dialog = None`, call `window.set_settings_enabled(settings_store is not None)` in `__init__`, and connect `_window.settings_requested` to `_on_settings_requested` in `start`. Import `ApplicationSettings` and `JsonApplicationSettingsStore` from `airplay_linux.storage`, and import `MirrorResolutionSettingsDialog` from `ui.dialogs`.

- [ ] **Step 6: Add presenter flow tests and update user documentation**

Extend `PresenterRig` with the memory settings store written in Step 1. Update the store's `fail_save` flag in the test to prove that persistence errors stay in the dialog and a later successful retry closes it. Update the Running section of `README.md` to say that the Settings button can save the app-wide Mirror maximum for the next launch, Automatic restores receiver negotiation, and an explicit CLI maximum overrides the saved GUI setting. Run:

```bash
QT_QPA_PLATFORM=offscreen pytest -q tests/ui/test_dashboard_widgets.py tests/ui/test_presenter.py
```

Expected: PASS, including existing Virtual output resolution tests.

- [ ] **Step 7: Run the application and storage regression set**

Run:

```bash
pytest -q tests/storage/test_application_settings.py tests/app/test_composition.py tests/app/test_runtime_regressions.py tests/ui/test_dashboard_widgets.py tests/ui/test_presenter.py
```

Expected: PASS. Confirm the new tests cover storage round-trip and failure, CLI precedence, state-root selection, Settings dialog validation, save failure, restart notice, and production presenter wiring.

- [ ] **Step 8: Commit**

```bash
git add src/airplay_linux/ui/dialogs.py src/airplay_linux/ui/window.py src/airplay_linux/ui/presenter.py tests/ui/test_dashboard_widgets.py tests/ui/test_presenter.py README.md
git commit -m "feat(ui): configure Mirror maximum resolution"
```
