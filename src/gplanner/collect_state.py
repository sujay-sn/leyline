"""When ``gplanner collect --auto`` may read HoYoLAB.

The scheduler calls ``collect --auto`` every 5 minutes, so it has to be careful
with the account: it reads HoYoLAB once a server day, and again only for a
Refresh, with limits that hold even when something keeps failing
(DESIGN.md, M11b phase 3 plan):

* refused cookies stop it until ``.env`` changes (its modified time, never its contents);
* any other failure backs off: 30 minutes, then 1, 2 and 4 hours, at most 6;
* a collection that was read but not pushed is pushed again from the saved file,
  without reading HoYoLAB again;
* at most one collection every 15 minutes, and at most 6 per server day.

``gplanner collect`` without ``--auto`` always runs (you asked for it), but it's
recorded here too. Times are UTC throughout. This module makes no network calls.
"""

from __future__ import annotations

import datetime
import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from gplanner.config import project_root

DAILY_LIMIT = 6
MIN_GAP = datetime.timedelta(minutes=15)
FIRST_RETRY = datetime.timedelta(minutes=30)
MAX_RETRY = datetime.timedelta(hours=6)


def default_state_file() -> Path:
    return project_root() / ".cache" / "collect" / "state.json"


@dataclass
class CollectState:
    # The last collection that read the account.
    server_day: str | None = None
    collected_at: str | None = None
    # The last time HoYoLAB was asked, whatever came of it.
    last_attempt_at: str | None = None
    failures: int = 0  # in a row
    cookies_expired: bool = False
    # Read but not pushed: out/collection.json is waiting to go to the app.
    unpushed: bool = False
    # Collections that asked HoYoLAB on ``day``.
    day: str | None = None
    attempts: int = 0


def load(path: Path) -> CollectState:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return CollectState()
    if not isinstance(raw, dict):
        return CollectState()
    known = {f.name for f in fields(CollectState)}
    try:
        return CollectState(**{k: v for k, v in raw.items() if k in known})
    except TypeError:
        return CollectState()


def save(path: Path, state: CollectState) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".state-", suffix=".tmp", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(asdict(state), handle)
        os.replace(tmp_path, path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _at(value: str | None) -> datetime.datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def retry_after(failures: int) -> datetime.timedelta:
    """How long to wait after ``failures`` failures in a row."""
    return min(FIRST_RETRY * 2 ** max(failures - 1, 0), MAX_RETRY)


def decide(
    state: CollectState,
    *,
    now: datetime.datetime,
    today: datetime.date,
    env_changed_at: datetime.datetime | None,
    refresh_asked: Callable[[], str | None],
) -> tuple[str | None, str]:
    """("collect" | "push" | None, why). ``refresh_asked`` is called only when it matters."""
    day = today.isoformat()
    last = _at(state.last_attempt_at)
    if state.unpushed and state.server_day == day:
        return "push", "the last collection wasn't pushed yet"
    if state.cookies_expired:
        if env_changed_at is None or last is None or env_changed_at <= last:
            return None, "HoYoLAB refused the cookies; waiting for .env to change"
    elif state.failures and last is not None and now < last + retry_after(state.failures):
        return None, f"backing off after {state.failures} failed collection(s)"
    if last is not None and now - last < MIN_GAP:
        return None, "asked HoYoLAB less than 15 minutes ago"
    if (state.attempts if state.day == day else 0) >= DAILY_LIMIT:
        return None, f"already asked HoYoLAB {DAILY_LIMIT} times this server day"
    if state.server_day != day:
        return "collect", "new server day" if state.server_day else "no collection yet"
    asked = refresh_asked()
    if asked:
        return "collect", f"Refresh asked for at {asked}"
    return None, "nothing to do"


def record_attempt(
    state: CollectState,
    *,
    now: datetime.datetime,
    today: datetime.date,
    server_day: str,
    collected_at: str,
    read_account: bool,
    cookies_expired: bool,
    pushed: bool,
) -> CollectState:
    """The state after asking HoYoLAB. ``read_account`` means the roster came back."""
    day = today.isoformat()
    attempts = (state.attempts if state.day == day else 0) + 1
    ok = read_account and not cookies_expired
    return CollectState(
        server_day=server_day if ok else state.server_day,
        collected_at=collected_at if ok else state.collected_at,
        last_attempt_at=now.isoformat(timespec="seconds"),
        failures=0 if ok else state.failures + 1,
        cookies_expired=cookies_expired,
        unpushed=ok and not pushed,
        day=day,
        attempts=attempts,
    )
