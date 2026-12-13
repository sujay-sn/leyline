"""HoYoLAB access through genshin.py.

This module and ``map.py`` are the only places that import genshin.py or talk
to HoYoLAB (DESIGN.md section 3). Everything returned from here is one of the
project's own models, and every genshin.py error is turned into a
``HoyolabError`` subclass so callers never handle library exceptions.

Methods used, checked against genshin.py 1.7.32 (the pinned version):

* ``Client.get_genshin_detailed_characters(uid)``: ``character/list`` then
  ``character/detail`` for every owned ID. Two requests for the whole roster.
* ``Client.get_genshin_notes(uid, autoauth=False)``: Real-Time Notes
  (``dailyNote``), one request. ``autoauth=False`` makes it fail instead of
  turning Real-Time Notes on for the account.
* ``Client.get_partial_genshin_user(uid)``: the Battle Chronicle summary
  (``index``), one request. Used for exploration: oculi and chests collected,
  region and sub-area percentages, offerings. Read-only.
* ``Client.get_character_details(id)``: calculator ``sync/avatar/detail``, one
  request per character. Needs calculator sync turned on in HoYoLAB. Used for
  characters whose base talents can't be worked out from character detail, and
  for the talent group IDs the calculator needs.
* ``Client.calculator()`` with ``set_character(id, current, target, element=)``
  and ``add_talent(group_id, current, target)``, then ``calculate()``: the
  calculator's ``v2/compute``, one request. ``with_current_talents`` isn't used
  because it picks talents by position without skipping passives, and reads
  current levels from the response instead of the request.
* ``Client.request_calculator("batch_compute", api_version=3, data=...)``: the
  calculator's ``v3/batch_compute``. With ``uid`` and ``region`` it also says
  what the account lacks, which is how inventory is read.

Calls that would change account settings are avoided on purpose:
``get_genshin_notes`` always gets ``autoauth=False``, and
``get_calculator_characters(sync=True)`` is not used because it turns on
calculator sync silently.
"""

from __future__ import annotations

import asyncio
import dataclasses
import datetime
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol, TypeVar

import aiohttp
import genshin
import pydantic
from genshin.client.components.calculator.calculator import Calculator

from gplanner.config import ConfigError, Settings
from gplanner.hoyolab.map import english_link
from gplanner.models import (
    OCULUS_KINDS,
    TALENT_SLOTS,
    AreaProgress,
    ArtifactSnapshot,
    ArtifactStat,
    BatchCostResult,
    BatchMaterialSource,
    CharacterSnapshot,
    CharacterStat,
    ChestCounts,
    CostPurpose,
    CostRequest,
    DailyNotes,
    ExplorationStats,
    MaterialCost,
    Offering,
    RegionExploration,
    RosterResult,
    Talents,
    WeaponSnapshot,
    ascension_for_level,
)

T = TypeVar("T")

# HoYoLAB's skill_type for talents you can level. 2 is passives.
_ACTIVE_SKILL_TYPE = 1
# Constellations that raise one talent by 3 levels (DESIGN.md section 4.1).
_BONUS_CONSTELLATIONS = (3, 5)
_TALENT_BONUS = 3
# Calculator retcode when sync is off (genshin.errors maps it to a plain message).
_CALCULATOR_SYNC_OFF = -502002
# The Traveler's two IDs. The calculator is told their element.
TRAVELER_IDS = frozenset({10000005, 10000007})
_ELEMENT_IDS = {name: key for key, name in genshin.models.CALCULATOR_ELEMENTS.items()}


class HoyolabError(Exception):
    """A HoYoLAB step failed. The message is safe to print: it never holds secrets.

    ``retcode`` is HoYoLAB's error code when the API returned one, so callers
    can branch on it instead of parsing the message.
    """

    def __init__(self, message: str, *, retcode: int | None = None) -> None:
        super().__init__(message)
        self.retcode = retcode


class HoyolabAuthError(HoyolabError):
    """The cookies were rejected. They need refreshing."""


class HoyolabCaptchaError(HoyolabError):
    """HoYoLAB asked for a captcha. Most likely the run came from a cloud IP."""


class HoyolabUnavailableError(HoyolabError):
    """Transient errors or rate limits outlasted the retries."""


class GenshinApi(Protocol):
    """The slice of ``genshin.Client`` this module uses. Tests pass a fake."""

    async def get_genshin_detailed_characters(
        self, uid: int | None = None
    ) -> genshin.models.GenshinDetailCharacters: ...

    async def get_character_details(
        self, character: int, *, uid: int | None = None
    ) -> genshin.models.CalculatorCharacterDetails: ...

    def calculator(self) -> Calculator: ...

    async def request_calculator(
        self,
        endpoint: str,
        *,
        method: str = "POST",
        lang: str | None = None,
        params: Mapping[str, Any] | None = None,
        data: Mapping[str, Any] | None = None,
        api_version: int = 1,
    ) -> Mapping[str, Any]: ...

    async def get_genshin_notes(
        self, uid: int | None = None, *, autoauth: bool = True
    ) -> genshin.models.Notes: ...

    async def get_partial_genshin_user(
        self, uid: int | None = None
    ) -> genshin.models.PartialGenshinUserStats: ...


_RETRYABLE: tuple[type[BaseException], ...] = (
    genshin.errors.VisitsTooFrequently,
    aiohttp.ClientError,
    TimeoutError,
)


def _is_captcha(exc: genshin.errors.GenshinException) -> bool:
    return (
        isinstance(exc, genshin.errors.GeetestError | genshin.errors.DailyGeetestTriggered)
        or exc.retcode in genshin.constants.GEETEST_RETCODES
    )


class HoyolabClient:
    """Async adapter over genshin.py for one account."""

    def __init__(
        self,
        api: GenshinApi,
        uid: int,
        *,
        retries: int = 3,
        backoff_seconds: float = 1.0,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ) -> None:
        self._api = api
        self.uid = uid
        self._retries = retries
        self._backoff = backoff_seconds
        self._sleep = sleep

    def __repr__(self) -> str:
        # Never show the UID or anything from the underlying client.
        return f"{type(self).__name__}()"

    @classmethod
    def from_settings(cls, settings: Settings) -> HoyolabClient:
        required = {
            "HOYOLAB_LTUID_V2": settings.hoyolab_ltuid_v2,
            "HOYOLAB_LTOKEN_V2": settings.hoyolab_ltoken_v2,
            "HOYOLAB_LTMID_V2": settings.hoyolab_ltmid_v2,
            "GENSHIN_UID": settings.genshin_uid,
        }
        missing = [key for key, value in required.items() if not value]
        if missing:
            raise ConfigError(f"Missing in .env: {', '.join(missing)}")
        try:
            uid = int(settings.genshin_uid or "")
        except ValueError:
            raise ConfigError("GENSHIN_UID must be a number") from None

        cookies = {
            "ltuid_v2": settings.hoyolab_ltuid_v2,
            "ltoken_v2": settings.hoyolab_ltoken_v2,
            "ltmid_v2": settings.hoyolab_ltmid_v2,
        }
        api = genshin.Client(cookies, game=genshin.Game.GENSHIN, uid=uid, lang="en-us")
        return cls(api, uid)

    async def _call(self, step: str, fn: Callable[[], Awaitable[T]]) -> T:
        """Run one HoYoLAB request with retries, mapping errors (DESIGN.md section 11)."""
        attempt = 0
        while True:
            try:
                return await fn()
            except genshin.errors.InvalidCookies as exc:
                raise HoyolabAuthError(
                    f"{step}: HoYoLAB rejected the cookies ({exc}). "
                    "Refresh HOYOLAB_LTUID_V2, HOYOLAB_LTOKEN_V2 and HOYOLAB_LTMID_V2 in .env.",
                    retcode=exc.retcode or None,
                ) from None
            except _RETRYABLE as exc:
                if attempt >= self._retries:
                    raise HoyolabUnavailableError(
                        f"{step}: still failing after {self._retries} retries ({exc!s})"
                    ) from None
                await self._sleep(self._backoff * 2**attempt)
                attempt += 1
            except genshin.errors.GenshinException as exc:
                if _is_captcha(exc):
                    raise HoyolabCaptchaError(
                        f"{step}: HoYoLAB asked for a captcha ({exc}). "
                        "This usually means the request came from a cloud IP. Run it locally.",
                        retcode=exc.retcode or None,
                    ) from None
                raise HoyolabError(f"{step}: {exc}", retcode=exc.retcode or None) from None
            except pydantic.ValidationError as exc:
                raise HoyolabError(
                    f"{step}: the response no longer matches genshin.py's model, "
                    f"so the API probably changed ({exc.error_count()} errors)"
                ) from None

    async def fetch_roster(self) -> RosterResult:
        """Every owned character with level, constellation, base talents and weapon.

        Base talents come from character detail with constellation bonuses taken
        off. When that can't be done reliably for a character, their talents
        come from the calculator instead (one request each).
        """
        data = await self._call(
            "Character list", lambda: self._api.get_genshin_detailed_characters(self.uid)
        )
        characters: list[CharacterSnapshot] = []
        warnings: list[str] = []
        notes: list[str] = []
        for raw in data.characters:
            snapshot, reason = normalize_character(raw)
            if reason is not None:
                try:
                    talents = await self.fetch_base_talents(snapshot.hoyo_id)
                except HoyolabAuthError:
                    raise
                except HoyolabError as exc:
                    warnings.append(
                        f"{snapshot.name}: {reason}, and the calculator fallback failed "
                        f"({exc}). Talents left out of this sync."
                    )
                else:
                    snapshot = dataclasses.replace(snapshot, talents=talents)
                    notes.append(f"{snapshot.name}: talents from the calculator ({reason})")
            characters.append(snapshot)
        return RosterResult(tuple(characters), tuple(warnings), tuple(notes))

    async def _calculator_details(
        self, character_id: int
    ) -> genshin.models.CalculatorCharacterDetails:
        async def request() -> genshin.models.CalculatorCharacterDetails:
            return await self._api.get_character_details(character_id, uid=self.uid)

        try:
            return await self._call("Calculator character details", request)
        except HoyolabError as exc:
            if exc.retcode == _CALCULATOR_SYNC_OFF:
                raise HoyolabError(
                    "Calculator sync is off. Turn it on in HoYoLAB's Enhancement "
                    "Progression Calculator, then run again.",
                    retcode=exc.retcode,
                ) from None
            raise

    async def fetch_base_talents(self, character_id: int) -> Talents:
        """Talent levels from the calculator, which works on base levels.

        The fallback for ``fetch_roster`` when character detail can't settle
        base levels. The live test also uses it to check the bonus removal.
        """
        slots = _talent_slots(await self._calculator_details(character_id))
        return Talents(
            normal=slots["normal"].level, skill=slots["skill"].level, burst=slots["burst"].level
        )

    async def fetch_cost(self, request: CostRequest) -> tuple[MaterialCost, ...]:
        """Materials to take one character from current to target levels.

        Covers character level and talents. The talent group IDs come from the
        calculator's character details, one extra request made only when a
        talent is being raised. Current levels come from the request, not from
        that response, so the request alone settles the answer and can be cached.
        """
        if request.is_empty:
            return ()
        calculator = self._api.calculator()
        element = None
        if request.hoyo_id in TRAVELER_IDS and request.element:
            element = _ELEMENT_IDS.get(request.element)
        calculator.set_character(
            request.hoyo_id, request.level_current, request.level_target, element=element
        )
        if (
            request.has_weapon
            and request.weapon_id is not None
            and request.weapon_level_current is not None
            and request.weapon_level_target is not None
        ):
            calculator.set_weapon(
                request.weapon_id, request.weapon_level_current, request.weapon_level_target
            )
        slot_by_group: dict[int, str] = {}
        if request.talents:
            slots = _talent_slots(await self._calculator_details(request.hoyo_id))
            slot_by_group = {talent.group_id: slot for slot, talent in slots.items()}
            for step in request.talents:
                calculator.add_talent(slots[step.slot].group_id, step.current, step.target)
        result = await self._call("Calculator", calculator.calculate)
        return total_costs(result, request, slot_by_group)

    async def fetch_batch_costs(self, requests: Sequence[CostRequest]) -> BatchCostResult:
        """Costs, live inventory shortages, and material sources via v3/batch_compute.

        Sending top-level ``uid`` and ``region`` populates ``has_user_info`` and
        returns real ``lack_num`` shortages (including craftable lower tiers).
        """
        active = [req for req in requests if not req.is_empty]
        if not active:
            return BatchCostResult({}, (), {}, {}, False)

        items: list[dict[str, Any]] = []
        talent_groups: dict[int, dict[int, str]] = {}
        for req in active:
            groups: dict[str, int] = {}
            if req.talents:
                slots = _talent_slots(await self._calculator_details(req.hoyo_id))
                groups = {slot: t.group_id for slot, t in slots.items()}
                talent_groups[req.hoyo_id] = {group: slot for slot, group in groups.items()}
            items.append(batch_item(req, groups))

        region = genshin.utility.recognize_genshin_server(self.uid)
        raw = await self._call(
            "Batch calculator",
            lambda: self._api.request_calculator(
                "batch_compute",
                api_version=3,
                data={"items": items, "uid": str(self.uid), "region": region},
            ),
        )
        return parse_batch_result(raw, active, talent_groups)

    async def fetch_notes(self) -> DailyNotes:
        """Resin, commissions, expeditions, teapot and weekly boss discounts.

        Never turns Real-Time Notes on: if they're off, this fails and says so.
        """
        notes = await self._call(
            "Real-Time Notes", lambda: self._api.get_genshin_notes(self.uid, autoauth=False)
        )
        return notes_from(notes)

    async def fetch_exploration(self) -> ExplorationStats:
        """Oculi, chests, region and sub-area percentages from the Battle Chronicle."""
        stats = await self._call(
            "Exploration", lambda: self._api.get_partial_genshin_user(self.uid)
        )
        return exploration_from(stats)


# genshin.py's Stats field for each oculus kind.
_OCULUS_FIELDS = {
    "anemoculus": "anemoculi",
    "geoculus": "geoculi",
    "electroculus": "electroculi",
    "dendroculus": "dendroculi",
    "hydroculus": "hydroculi",
    "pyroculus": "pyroculi",
    "lunoculus": "lunoculi",
    "cryoculus": "cryoculi",
}


def exploration_from(stats: genshin.models.PartialGenshinUserStats) -> ExplorationStats:
    """genshin.py's Battle Chronicle summary as the project's own model.

    Percentages come as per-mille from HoYoLAB; genshin.py's ``explored`` turns
    them into percent. Regions keep HoYoLAB's order.
    """
    s = stats.stats
    regions = tuple(
        RegionExploration(
            region_id=e.id,
            parent_id=e.parent_id,
            name=e.name,
            explored=round(e.explored, 1),
            offerings=tuple(Offering(o.name, o.level) for o in e.offerings),
            areas=tuple(
                AreaProgress(a.name, round(a.explored, 1)) for a in e.area_exploration_list
            ),
            icon=e.icon,
            background=e.background_image,
        )
        for e in stats.explorations
    )
    return ExplorationStats(
        regions=regions,
        oculi=tuple((kind, int(getattr(s, _OCULUS_FIELDS[kind]))) for kind in OCULUS_KINDS),
        chests=ChestCounts(
            common=s.common_chests,
            exquisite=s.exquisite_chests,
            precious=s.precious_chests,
            luxurious=s.luxurious_chests,
            remarkable=s.remarkable_chests,
        ),
        achievements=s.achievements,
        waypoints=s.unlocked_waypoints,
        domains=s.unlocked_domains,
    )


def notes_from(notes: genshin.models.Notes) -> DailyNotes:
    """genshin.py's ``Notes`` as the project's own model."""
    return DailyNotes(
        current_resin=notes.current_resin,
        max_resin=notes.max_resin,
        resin_full_in_seconds=max(int(notes.remaining_resin_recovery_time.total_seconds()), 0),
        completed_commissions=notes.completed_commissions,
        max_commissions=notes.max_commissions,
        commission_reward_claimed=notes.claimed_commission_reward,
        weekly_discounts_left=notes.remaining_resin_discounts,
        max_weekly_discounts=notes.max_resin_discounts,
        expeditions_finished=sum(1 for e in notes.expeditions if e.finished),
        expeditions_out=len(notes.expeditions),
        max_expeditions=notes.max_expeditions,
        realm_currency=notes.current_realm_currency,
        max_realm_currency=notes.max_realm_currency,
        transformer_ready_in_seconds=_seconds_left(notes.remaining_transformer_recovery_time),
    )


def _seconds_left(remaining: datetime.timedelta | None) -> int | None:
    # total_seconds, not .seconds: genshin.py's TransformerTimedelta redefines
    # .seconds as the seconds part of the clock time.
    if remaining is None:
        return None
    return max(int(remaining.total_seconds()), 0)


def batch_item(request: CostRequest, groups: Mapping[str, int]) -> dict[str, Any]:
    """One character's entry for ``v3/batch_compute``.

    ``groups`` maps talent slots to the calculator's group IDs; talents without
    one are left out.
    """
    item: dict[str, Any] = {
        "avatar_id": request.hoyo_id,
        "avatar_level_current": request.level_current,
        "avatar_level_target": request.level_target,
    }
    if request.hoyo_id in TRAVELER_IDS and request.element:
        element_id = _ELEMENT_IDS.get(request.element)
        if element_id:
            item["element_attr_id"] = element_id
    skills = [
        {"id": groups[step.slot], "level_current": step.current, "level_target": step.target}
        for step in request.talents
        if step.slot in groups
    ]
    if skills:
        item["skill_list"] = skills
    if request.has_weapon:
        item["weapon"] = {
            "id": request.weapon_id,
            "level_current": request.weapon_level_current,
            "level_target": request.weapon_level_target,
        }
    return item


def talent_groups_from_skill_list(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Normal attack, skill and burst group IDs from ``avatarSkill/list``.

    The planner reads this list through the app's calculator relay. Talents you
    can level have ``max_level`` 10. Passives and extras such as an alternate
    sprint have 1, so they're dropped first (DESIGN.md, calculator relay).
    """
    levelable = [row for row in rows if int(row.get("max_level") or 0) > 1]
    picked = _talents_from_levels(levelable)
    if picked is None:
        raise HoyolabError(
            f"Calculator talent list: expected 3 or 4 talents you can level, got {len(levelable)}"
        )
    return {slot: int(row["group_id"]) for slot, row in zip(TALENT_SLOTS, picked, strict=True)}


def _talent_slots(
    details: genshin.models.CalculatorCharacterDetails,
) -> dict[str, genshin.models.CalculatorTalent]:
    """Normal attack, skill and burst from the calculator's talent list.

    Not genshin.py's upgradeable_talents: it always returns three and only
    looks for the sprint at index 2. Passives are dropped first here.
    """
    active = [t for t in details.talents if t.type != "passive"]
    picked = _talents_from_levels(active)
    if picked is None:
        raise HoyolabError(
            f"Calculator character details: expected 3 or 4 non-passive talents, got {len(active)}"
        )
    return dict(zip(TALENT_SLOTS, picked, strict=True))


# (kind, current, target) for one part of a calculator answer, or None when it's unknown.
_PurposeKey = tuple[str, int, int] | None
# (item_id, name, icon, amount) for one material line.
_CostLine = tuple[int, str, str | None, int]


def _sum_costs(
    parts: Sequence[tuple[_PurposeKey, Sequence[_CostLine]]],
) -> tuple[MaterialCost, ...]:
    """Materials summed by item in first-seen order, keeping what each part paid for."""
    names: dict[int, str] = {}
    icons: dict[int, str | None] = {}
    quantities: dict[int, int] = {}
    purposes: dict[int, dict[tuple[str, int, int], int]] = {}
    for purpose, lines in parts:
        for item_id, name, icon, amount in lines:
            if amount <= 0:
                continue
            if item_id not in quantities:
                names[item_id] = name
                icons[item_id] = None
                quantities[item_id] = 0
                purposes[item_id] = {}
            quantities[item_id] += amount
            icons[item_id] = icons[item_id] or icon or None
            if purpose is not None:
                purposes[item_id][purpose] = purposes[item_id].get(purpose, 0) + amount
    return tuple(
        MaterialCost(
            item_id=item_id,
            name=names[item_id],
            quantity=quantity,
            icon=icons[item_id],
            purposes=tuple(
                CostPurpose(kind=kind, current=current, target=target, quantity=qty)
                for (kind, current, target), qty in purposes[item_id].items()
            ),
        )
        for item_id, quantity in quantities.items()
    )


def _level_purpose(request: CostRequest | None) -> _PurposeKey:
    if request is None or request.level_target <= request.level_current:
        return None
    return ("level", request.level_current, request.level_target)


def _weapon_purpose(request: CostRequest | None) -> _PurposeKey:
    if (
        request is None
        or not request.has_weapon
        or request.weapon_level_current is None
        or request.weapon_level_target is None
    ):
        return None
    return ("weapon", request.weapon_level_current, request.weapon_level_target)


def _talent_purpose(
    group_id: int | None,
    current: int,
    target: int,
    index: int,
    request: CostRequest | None,
    slot_by_group: Mapping[int, str],
) -> _PurposeKey:
    """The talent a skills_consume entry is for: by group ID, else by position in the request."""
    slot = slot_by_group.get(group_id) if group_id is not None else None
    if slot is None and request is not None and index < len(request.talents):
        slot = request.talents[index].slot
    if slot is None:
        return None
    return (slot, current, target)


def total_costs(
    result: genshin.models.CalculatorResult,
    request: CostRequest | None = None,
    slot_by_group: Mapping[int, str] | None = None,
) -> tuple[MaterialCost, ...]:
    """Level, talent, and weapon materials summed by item, in the calculator's order.

    With the request (and the talent group IDs it used), each material also keeps
    what it's for: the level, each talent and the weapon.
    """
    groups = slot_by_group or {}

    def lines(items: Sequence[genshin.models.CalculatorConsumable]) -> list[_CostLine]:
        return [(item.id, item.name, item.icon or None, item.amount) for item in items]

    parts: list[tuple[_PurposeKey, Sequence[_CostLine]]] = [
        (_level_purpose(request), lines(result.character)),
        (_weapon_purpose(request), lines(result.weapon)),
    ]
    for index, talent in enumerate(result.talents):
        purpose = _talent_purpose(
            talent.info.talent_id,
            talent.info.current,
            talent.info.target,
            index,
            request,
            groups,
        )
        parts.append((purpose, lines(talent.materials)))
    return _sum_costs(parts)


_DROP_DAY_NAMES: dict[int, str] = {
    0: "Mon",
    1: "Tue",
    2: "Wed",
    3: "Thu",
    4: "Fri",
    5: "Sat",
    6: "Sun",
}
_ORDERED_DAYS: tuple[str, ...] = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")


def parse_drop_days(raw_days: Sequence[Any]) -> tuple[str, ...]:
    """Convert HoYoLAB ``drop_day`` weekday integers/strings (0=Mon..6=Sun) to short names."""
    picked: set[str] = set()
    for day in raw_days:
        try:
            idx = int(day)
        except (TypeError, ValueError):
            continue
        name = _DROP_DAY_NAMES.get(idx)
        if name is not None:
            picked.add(name)
    return tuple(name for name in _ORDERED_DAYS if name in picked)


def _raw_lines(entries: Sequence[Mapping[str, Any]] | None) -> list[_CostLine]:
    return [
        (int(e["id"]), str(e["name"]), e.get("icon") or None, int(e.get("num") or 0))
        for e in entries or ()
    ]


def _batch_item_costs(
    item: Mapping[str, Any], request: CostRequest, slot_by_group: Mapping[int, str]
) -> tuple[MaterialCost, ...]:
    parts: list[tuple[_PurposeKey, Sequence[_CostLine]]] = [
        (_level_purpose(request), _raw_lines(item.get("avatar_consume"))),
        (_weapon_purpose(request), _raw_lines(item.get("weapon_consume"))),
    ]
    for index, skill in enumerate(item.get("skills_consume") or ()):
        info = skill.get("skill_info") or {}
        group_id = info.get("id")
        purpose = _talent_purpose(
            int(group_id) if group_id is not None else None,
            int(info.get("level_current") or 0),
            int(info.get("level_target") or 0),
            index,
            request,
            slot_by_group,
        )
        parts.append((purpose, _raw_lines(skill.get("consume_list"))))
    return _sum_costs(parts)


def parse_batch_result(
    raw: Mapping[str, Any],
    requests: Sequence[CostRequest],
    talent_groups: Mapping[int, Mapping[int, str]] | None = None,
) -> BatchCostResult:
    """Parse HoYoLAB ``v3/batch_compute`` JSON into project models.

    ``talent_groups`` maps each character's talent group IDs to normal, skill or
    burst, so each material keeps which talent it's for. Without it, talents are
    matched by their order in the request.
    """
    groups = talent_groups or {}
    has_user_info = bool(raw.get("has_user_info"))
    available: dict[int, int] = {}
    for entry in raw.get("available_material") or ():
        amount = int(entry.get("num") or 0)
        if amount > 0:
            available[int(entry["id"])] = amount

    overall_list: list[MaterialCost] = []
    for entry in raw.get("overall_consume") or ():
        amount = int(entry.get("num") or 0)
        if amount <= 0:
            continue
        lack = entry.get("lack_num")
        overall_list.append(
            MaterialCost(
                item_id=int(entry["id"]),
                name=str(entry["name"]),
                quantity=amount,
                icon=entry.get("icon") or None,
                lacking=int(lack) if lack is not None else None,
            )
        )

    raw_items = raw.get("items") or ()
    if len(raw_items) != len(requests):
        raise HoyolabError(
            f"Batch calculator: expected {len(requests)} item(s), got {len(raw_items)}"
        )

    per_character: dict[int, tuple[MaterialCost, ...]] = {}
    for req, item in zip(requests, raw_items, strict=True):
        per_character[req.hoyo_id] = _batch_item_costs(item, req, groups.get(req.hoyo_id, {}))

    sources: dict[int, BatchMaterialSource] = {}
    omc = raw.get("overall_material_consume") or {}
    if isinstance(omc, Mapping):
        for bucket in ("avatar_consume", "avatar_skill_consume", "weapon_consume"):
            for entry in omc.get(bucket) or ():
                mat_source = str(entry.get("material_source") or "")
                domain = entry.get("dungeon_calendar") or {}
                monster = entry.get("monster") or {}
                raw_map_url = entry.get("map_url") or None
                map_url = english_link(str(raw_map_url)) if raw_map_url else None
                for consume in entry.get("consume") or ():
                    item_id = int(consume["id"])
                    candidate = BatchMaterialSource(
                        item_id=item_id,
                        material_source=mat_source,
                        domain_name=domain.get("dungeon_name") or None,
                        drop_days=parse_drop_days(domain.get("drop_day") or ()),
                        monster_name=monster.get("monster_name") or None,
                        monster_icon=monster.get("monster_icon") or None,
                        map_url=map_url,
                    )
                    existing = sources.get(item_id)
                    if existing is None or (
                        existing.material_source == "MT_SPECIAL" and mat_source != "MT_SPECIAL"
                    ):
                        sources[item_id] = candidate

    return BatchCostResult(
        per_character=per_character,
        overall=tuple(overall_list),
        available=available,
        sources=sources,
        has_user_info=has_user_info,
    )


def _talents_from_levels(talents: Sequence[T]) -> tuple[T, T, T] | None:
    """Normal attack, skill and burst from a character's active talents, in order.

    Most characters have three. A few (alternate sprint, like Kamisato Ayaka or
    Mona) have a fourth that sits before the burst, so the burst is always the
    last one. The live test prints the four-talent characters so this ordering
    can be confirmed. Any other count returns None.
    """
    if len(talents) not in (3, 4):
        return None
    return talents[0], talents[1], talents[-1]


def _most_specific(matched: dict[str, str]) -> list[str]:
    """Keys of matched talent names, minus any name that's part of a longer match.

    An effect naming "Foo Bar" also contains "Foo", so a talent called "Foo"
    would otherwise count as named too.
    """
    folded = {key: name.casefold() for key, name in matched.items()}
    return [
        key
        for key, name in folded.items()
        if not any(other != key and name in longer for other, longer in folded.items())
    ]


def base_talents_from_detail(
    raw: genshin.models.GenshinDetailCharacter,
) -> tuple[Talents | None, str | None]:
    """Base talent levels from character detail, or None and the reason it can't tell.

    Character detail levels include constellation bonuses. Each unlocked C3
    and C5 raises one talent by 3, and its effect text names that talent, so
    the bonus is taken off the talent it names. If an effect names no talent
    or several, or the constellation data doesn't match the constellation
    count, the caller falls back to the calculator.
    """
    active = [s for s in raw.skills if s.skill_type == _ACTIVE_SKILL_TYPE]
    if len(active) not in (3, 4):
        return None, f"expected 3 or 4 levelable talents, got {len(active)}"

    # With four, the third is the alternate sprint, which no constellation raises.
    talents = {"normal": active[0], "skill": active[1], "burst": active[-1]}
    levels = {key: skill.level for key, skill in talents.items()}

    expected = sum(1 for pos in _BONUS_CONSTELLATIONS if raw.constellation >= pos)
    unlocked = [c for c in raw.constellations if c.pos in _BONUS_CONSTELLATIONS and c.activated]
    if len(unlocked) != expected:
        return None, (
            f"C{raw.constellation} but {len(unlocked)} of C3/C5 shown as unlocked "
            "in the constellation data"
        )

    for constellation in unlocked:
        effect = constellation.effect.casefold()
        keys = _most_specific(
            {key: skill.name for key, skill in talents.items() if skill.name.casefold() in effect}
        )
        if len(keys) != 1:
            return None, f"C{constellation.pos} effect names {len(keys)} talents, expected 1"
        levels[keys[0]] -= _TALENT_BONUS

    if any(level < 1 for level in levels.values()):
        return None, "taking off constellation bonuses leaves a level below 1"
    return Talents(normal=levels["normal"], skill=levels["skill"], burst=levels["burst"]), None


def normalize_character(
    raw: genshin.models.GenshinDetailCharacter,
) -> tuple[CharacterSnapshot, str | None]:
    """Turn one genshin.py detailed character into a ``CharacterSnapshot``.

    Returns the snapshot and, when base talents couldn't be worked out, the
    reason. The snapshot's talents are None in that case.
    """
    talents, reason = base_talents_from_detail(raw)
    ascension, ambiguous = ascension_for_level(raw.level)
    weapon = raw.weapon

    active_skills = [s for s in raw.skills if s.skill_type == _ACTIVE_SKILL_TYPE]
    picked_skills = _talents_from_levels(active_skills)
    talent_icons = (
        tuple(str(s.icon) for s in picked_skills if getattr(s, "icon", ""))
        if picked_skills is not None
        else ()
    )

    artifacts = tuple(
        ArtifactSnapshot(
            id=a.id,
            name=a.name,
            slot=a.pos_name,
            set_name=a.set.name,
            rarity=a.rarity,
            level=a.level,
            main_stat=ArtifactStat(
                name=a.main_stat.info.name,
                value=a.main_stat.value,
                rolls=a.main_stat.times,
            ),
            sub_stats=tuple(
                ArtifactStat(name=s.info.name, value=s.value, rolls=s.times) for s in a.sub_stats
            ),
            icon=getattr(a, "icon", None) or None,
        )
        for a in (getattr(raw, "artifacts", None) or ())
    )

    raw_props = [
        *(getattr(raw, "selected_properties", None) or ()),
        *(getattr(raw, "extra_properties", None) or ()),
    ]
    seen_stats: set[str] = set()
    stats: list[CharacterStat] = []
    for prop in raw_props:
        stat_name = prop.info.name
        if not stat_name or stat_name in seen_stats:
            continue
        seen_stats.add(stat_name)
        stats.append(CharacterStat(name=stat_name, final=prop.final, base=prop.base, add=prop.add))

    snapshot = CharacterSnapshot(
        hoyo_id=raw.id,
        name=raw.name,
        element=raw.element,
        weapon_type=raw.weapon_type.name.title(),
        rarity=raw.rarity,
        level=raw.level,
        ascension=ascension,
        ascension_ambiguous=ambiguous,
        constellation=raw.constellation,
        talents=talents,
        weapon=WeaponSnapshot(
            hoyo_id=weapon.id,
            name=weapon.name,
            rarity=weapon.rarity,
            level=weapon.level,
            ascension=weapon.ascension,
            refinement=weapon.refinement,
            icon=getattr(weapon, "icon", None) or None,
        ),
        icon=getattr(raw, "icon", None) or None,
        display_image=getattr(raw, "display_image", None) or None,
        talent_icons=talent_icons,
        artifacts=artifacts,
        stats=tuple(stats),
    )
    return snapshot, reason
