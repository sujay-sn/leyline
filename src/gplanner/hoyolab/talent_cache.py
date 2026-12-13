"""Talent group IDs cached on disk.

The calculator names talents by group ID. They come from its public talent list,
one request per character, and only change when a character is reworked, so
they're kept in ``.cache/talent-groups/groups.json``. The Traveler is keyed by
element too, since their talents change with it. A missing or unreadable file
just means asking again.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path

from gplanner.config import project_root
from gplanner.models import TALENT_SLOTS

_FORMAT = 1


def default_cache_dir() -> Path:
    return project_root() / ".cache" / "talent-groups"


def cache_key(hoyo_id: int, element: str | None) -> str:
    return f"{hoyo_id}:{element}" if element else str(hoyo_id)


class TalentGroupCache:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self._groups: dict[str, dict[str, int]] | None = None

    @property
    def _path(self) -> Path:
        return self.folder / "groups.json"

    def _load(self) -> dict[str, dict[str, int]]:
        if self._groups is None:
            self._groups = {}
            try:
                raw = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                raw = None
            if isinstance(raw, Mapping) and raw.get("format") == _FORMAT:
                for key, groups in (raw.get("groups") or {}).items():
                    if (
                        isinstance(groups, Mapping)
                        and set(groups) == set(TALENT_SLOTS)
                        and all(type(v) is int for v in groups.values())
                    ):
                        self._groups[str(key)] = dict(groups)
        return self._groups

    def get(self, hoyo_id: int, element: str | None) -> dict[str, int] | None:
        found = self._load().get(cache_key(hoyo_id, element))
        return dict(found) if found is not None else None

    def put(self, hoyo_id: int, element: str | None, groups: Mapping[str, int]) -> None:
        self._load()[cache_key(hoyo_id, element)] = dict(groups)

    def save(self) -> None:
        """Write every entry, replacing the file in one step."""
        groups = self._load()
        self.folder.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".groups-", suffix=".tmp", dir=self.folder)
        tmp_path = Path(tmp_name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({"format": _FORMAT, "groups": groups}, handle, sort_keys=True)
            os.replace(tmp_path, self._path)
        except BaseException:
            tmp_path.unlink(missing_ok=True)
            raise
