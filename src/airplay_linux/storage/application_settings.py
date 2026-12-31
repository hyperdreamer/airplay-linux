"""Durable settings shared by every receiver in one application instance."""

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


def _reject_constant(_token: str) -> None:
    raise ValueError("non-finite JSON constants are not supported")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError("duplicate application settings field")
        values[key] = value
    return values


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
    """One exact-shape application record published through ``AtomicFiles``."""

    def __init__(self, files: AtomicFiles) -> None:
        if type(files) is not AtomicFiles:
            raise TypeError("files must be an AtomicFiles instance")
        self._files = files

    def load(self) -> Result[ApplicationSettings]:
        try:
            payload = self._files.read(APPLICATION_SETTINGS_NAME)
        except StorageError:
            return _storage_failure()
        if payload is None:
            return Ok(value=ApplicationSettings())
        try:
            document: Any = json.loads(
                payload.decode("utf-8"),
                parse_constant=_reject_constant,
                object_pairs_hook=_unique_object,
            )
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
                schema_version=version,
                mirror_max_resolution=size,
            ))
        except (UnicodeDecodeError, TypeError, ValueError, RecursionError):
            return _invalid_settings()

    def save(self, settings: ApplicationSettings) -> Result[None]:
        if type(settings) is not ApplicationSettings:
            return _invalid_settings()
        try:
            validated = ApplicationSettings(
                schema_version=settings.schema_version,
                mirror_max_resolution=settings.mirror_max_resolution,
            )
        except (TypeError, ValueError):
            return _invalid_settings()

        maximum = validated.mirror_max_resolution
        document = {
            "schema_version": validated.schema_version,
            "mirror_max_resolution": (
                None if maximum is None else {
                    "width": maximum.width,
                    "height": maximum.height,
                }
            ),
        }
        try:
            payload = json.dumps(
                document,
                ensure_ascii=True,
                allow_nan=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("ascii")
            self._files.write(APPLICATION_SETTINGS_NAME, payload)
        except (StorageError, TypeError, ValueError):
            return _storage_failure()
        return Ok(value=None)


__all__ = [
    "APPLICATION_SETTINGS_NAME",
    "APPLICATION_SETTINGS_VERSION",
    "ApplicationSettings",
    "JsonApplicationSettingsStore",
]
