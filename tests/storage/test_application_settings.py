from __future__ import annotations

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
