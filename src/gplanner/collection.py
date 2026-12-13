"""The account data the collector reads with your cookies, as one JSON document.

``gplanner collect`` runs on the PC, where the cookies are. It reads the roster,
Real-Time Notes, exploration and how much of each material you have, and pushes
them to the app as a collection. The planner, which has no cookies, plans from
the latest collection (DESIGN.md, M11b phase 3 plan).

Nothing here identifies the account: no UID, cookies or nickname. This module is
pure; the collector in ``cli.py`` does the fetching.
"""

from __future__ import annotations

import dataclasses
import json
import types
import typing
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from gplanner.models import (
    CostRequest,
    DailyNotes,
    ExplorationStats,
    RosterResult,
)

SCHEMA_VERSION = 1

# One resin comes back every 8 minutes.
RESIN_SECONDS = 8 * 60


class CollectionError(Exception):
    """A collection doesn't match the format. The message names the field."""


@dataclass(frozen=True)
class OwnedMaterial:
    """How much of a material you have toward the targets in ``Collection.inventory_for``.

    ``covered`` is the amount those targets need less what the calculator said
    is lacking, crafting from lower tiers included, the same figure ``run`` uses.
    It depends on what was asked: asked against bigger targets, the calculator
    spends more of the lower tiers on crafting, so it isn't a raw count.
    """

    item_id: int
    covered: int


@dataclass(frozen=True)
class Collection:
    """One collection. A part that couldn't be read is None, and ``failures`` says why."""

    collected_at: str  # ISO 8601, UTC
    server_day: str  # YYYY-MM-DD
    roster: RosterResult | None = None
    notes: DailyNotes | None = None
    exploration: ExplorationStats | None = None
    owned: tuple[OwnedMaterial, ...] | None = None
    # The calculator requests ``owned`` was read against: the build targets at
    # collection time. A target not among them gets estimated shortages.
    inventory_for: tuple[CostRequest, ...] = ()
    failures: tuple[str, ...] = ()
    cookies_expired: bool = False
    schema_version: int = SCHEMA_VERSION

    def owned_by_item(self) -> dict[int, int] | None:
        """Material ID to amount in hand, or None when inventory wasn't read."""
        if self.owned is None:
            return None
        return {m.item_id: m.covered for m in self.owned}


def notes_as_of(
    notes: DailyNotes, elapsed_seconds: int, *, new_day: bool, new_week: bool
) -> DailyNotes:
    """Real-Time Notes as they'd read ``elapsed_seconds`` after they were collected.

    Resin and the Parametric Transformer move on with time. After a server reset,
    commissions start over, and on a Monday reset so do the weekly boss discounts.
    Expeditions and the teapot can't be worked out, so they stay as collected.
    """
    elapsed = max(elapsed_seconds, 0)
    full_in = max(notes.resin_full_in_seconds - elapsed, 0)
    resin = notes.max_resin - -(
        -full_in // RESIN_SECONDS
    )  # ceil: a partly regained one isn't there
    transformer = notes.transformer_ready_in_seconds
    changes: dict[str, Any] = {
        "current_resin": max(notes.current_resin, min(resin, notes.max_resin)),
        "resin_full_in_seconds": full_in,
        "transformer_ready_in_seconds": None
        if transformer is None
        else max(transformer - elapsed, 0),
    }
    if new_day:
        changes["completed_commissions"] = 0
        changes["commission_reward_claimed"] = False
    if new_week:
        changes["weekly_discounts_left"] = notes.max_weekly_discounts
    return dataclasses.replace(notes, **changes)


# JSON


def to_jsonable(value: Any) -> Any:
    """Dataclasses as objects, tuples as lists. Field names are the JSON keys."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {f.name: to_jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    if isinstance(value, tuple | list):
        return [to_jsonable(item) for item in value]
    if isinstance(value, Mapping):
        return {str(key): to_jsonable(item) for key, item in value.items()}
    return value


def dumps(collection: Collection) -> str:
    return json.dumps(to_jsonable(collection), ensure_ascii=False)


def _fail(path: str, message: str) -> typing.NoReturn:
    raise CollectionError(f"{path}: {message}")


def _decode(tp: Any, raw: Any, path: str) -> Any:
    origin = typing.get_origin(tp)
    if origin is typing.Union or origin is types.UnionType:
        options = typing.get_args(tp)
        if raw is None:
            if type(None) in options:
                return None
            _fail(path, "must not be null")
        (inner,) = [option for option in options if option is not type(None)]
        return _decode(inner, raw, path)
    if origin is tuple:
        args = typing.get_args(tp)
        if not isinstance(raw, list):
            _fail(path, "must be a list")
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_decode(args[0], item, f"{path}[{i}]") for i, item in enumerate(raw))
        if len(raw) != len(args):
            _fail(path, f"must have {len(args)} items")
        pairs = enumerate(zip(args, raw, strict=True))
        return tuple(_decode(arg, item, f"{path}[{i}]") for i, (arg, item) in pairs)
    if dataclasses.is_dataclass(tp):
        return _decode_dataclass(tp, raw, path)
    if tp is bool:
        if not isinstance(raw, bool):
            _fail(path, "must be true or false")
        return raw
    if tp is int:
        if isinstance(raw, bool) or not isinstance(raw, int):
            _fail(path, "must be a whole number")
        return raw
    if tp is float:
        if isinstance(raw, bool) or not isinstance(raw, int | float):
            _fail(path, "must be a number")
        return float(raw)
    if tp is str:
        if not isinstance(raw, str):
            _fail(path, "must be text")
        return raw
    raise TypeError(f"{path}: no decoder for {tp!r}")  # a model change this module missed


def _decode_dataclass(cls: Any, raw: Any, path: str) -> Any:
    if not isinstance(raw, Mapping):
        _fail(path, "must be an object")
    hints = typing.get_type_hints(cls)
    fields = {f.name: f for f in dataclasses.fields(cls)}
    extra = sorted(set(raw) - set(fields))
    if extra:
        _fail(path, f"unknown field {extra[0]!r}")
    values: dict[str, Any] = {}
    for name, f in fields.items():
        if name in raw:
            values[name] = _decode(hints[name], raw[name], f"{path}.{name}")
        elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
            _fail(path, f"missing {name!r}")
    return cls(**values)


def from_jsonable(raw: Any) -> Collection:
    """A collection from its JSON, checked field by field."""
    if isinstance(raw, Mapping) and raw.get("schema_version") != SCHEMA_VERSION:
        raise CollectionError(
            f"schema_version: expected {SCHEMA_VERSION}, got {raw.get('schema_version')!r}"
        )
    collection = _decode_dataclass(Collection, raw, "collection")
    assert isinstance(collection, Collection)
    return collection


def loads(text: str) -> Collection:
    try:
        raw = json.loads(text)
    except ValueError as exc:
        raise CollectionError(f"not JSON ({exc})") from None
    return from_jsonable(raw)
