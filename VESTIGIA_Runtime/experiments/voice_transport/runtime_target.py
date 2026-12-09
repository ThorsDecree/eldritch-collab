"""Explicit Runtime-home binding for experimental voice bridges.

This identifies which already-created Runtime a trusted host selected. It is
not a Runtime registry, consent mechanism, or permission to load provider keys.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
from typing import Any

from vestigia.voice_continuity import VoiceScope


_IDENTIFIER = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_MAPPING_KEYS = {"runtime_id", "home_path", "resident_id", "room_id"}


@dataclass(frozen=True)
class VoiceRuntimeTarget:
    """A named, exact Runtime home and resident binding supplied by a host."""

    runtime_id: str
    home_path: Path
    resident_id: str
    room_id: str

    def __post_init__(self) -> None:
        if (not isinstance(self.runtime_id, str) or not _IDENTIFIER.fullmatch(self.runtime_id) or
                self.runtime_id.casefold() == "default" or
                not isinstance(self.resident_id, str) or not _IDENTIFIER.fullmatch(self.resident_id) or
                not isinstance(self.room_id, str) or not _IDENTIFIER.fullmatch(self.room_id)):
            raise ValueError("voice Runtime target must have a named route and valid resident/room IDs")
        if not isinstance(self.home_path, (str, Path)):
            raise ValueError("voice Runtime target home path is required")
        raw_path = str(self.home_path)
        if not raw_path or len(raw_path) > 4096 or "\x00" in raw_path:
            raise ValueError("voice Runtime target home path is invalid")
        path = Path(raw_path)
        if not path.is_absolute():
            raise ValueError("voice Runtime target home path must be absolute")
        try:
            resolved = path.resolve(strict=True)
        except (OSError, RuntimeError) as exc:
            raise ValueError("voice Runtime target home is unavailable") from exc
        if not resolved.is_dir():
            raise ValueError("voice Runtime target home is not a directory")
        object.__setattr__(self, "home_path", resolved)

    @classmethod
    def from_mapping(cls, value: object) -> "VoiceRuntimeTarget":
        if not isinstance(value, dict) or set(value) != _MAPPING_KEYS:
            raise ValueError("voice Runtime target descriptor is malformed")
        if not isinstance(value["home_path"], str):
            raise ValueError("voice Runtime target home path must be text")
        return cls(
            runtime_id=value["runtime_id"],
            home_path=Path(value["home_path"]),
            resident_id=value["resident_id"],
            room_id=value["room_id"],
        )

    def matches(self, runtime: Any, scope: VoiceScope) -> bool:
        """Check the selected path, Runtime config/DB, and session identity."""
        if not isinstance(scope, VoiceScope):
            return False
        try:
            target_home = self.home_path.resolve(strict=True)
            runtime_home = Path(runtime.home).resolve(strict=True)
            config_home = Path(runtime.config.home_path).resolve(strict=True)
            database_path = Path(runtime.db.path).resolve(strict=True)
            expected_database = (target_home / "memory" / "continuity.db").resolve(strict=True)
            return (
                target_home == runtime_home == config_home and
                database_path == expected_database and
                runtime.resident_id == self.resident_id == scope.resident_id and
                runtime.room_id == self.room_id == scope.room_id
            )
        except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
            return False

    def require_match(self, runtime: Any, scope: VoiceScope) -> None:
        if not self.matches(runtime, scope):
            raise ValueError("voice Runtime target does not match Runtime home and session scope")
