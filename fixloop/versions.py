"""Version ordering per ecosystem. Getting this wrong means picking a "fixed"
version that is actually older, so every comparison goes through here."""

from __future__ import annotations

import re
from functools import cmp_to_key

from packaging.version import InvalidVersion, Version

from .models import Ecosystem

_SEMVER = re.compile(
    r"^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$"
)


def _semver_key(v: str) -> tuple:
    m = _SEMVER.match(v.strip())
    if not m:
        nums = tuple(int(n) for n in re.findall(r"\d+", v)[:3])
        return (nums + (0,) * (3 - len(nums)), (1,))
    major, minor, patch, pre = m.groups()
    core = (int(major), int(minor or 0), int(patch or 0))
    if not pre:
        return (core, (1,))   # release sorts after any prerelease of the same core
    parts = []
    for p in pre.split("."):
        parts.append((0, int(p), "") if p.isdigit() else (1, 0, p))
    return (core, (0, tuple(parts)))


def key(v: str, eco: Ecosystem) -> tuple:
    if eco == Ecosystem.PYPI:
        try:
            return (0, Version(v))
        except InvalidVersion:
            return (1, tuple(int(n) for n in re.findall(r"\d+", v)))
    return _semver_key(v)


def compare(a: str, b: str, eco: Ecosystem) -> int:
    ka, kb = key(a, eco), key(b, eco)
    try:
        return (ka > kb) - (ka < kb)
    except TypeError:  # mixed valid / invalid PyPI versions
        return (str(a) > str(b)) - (str(a) < str(b))


def sort(versions: list[str], eco: Ecosystem) -> list[str]:
    return sorted(versions, key=cmp_to_key(lambda a, b: compare(a, b, eco)))


def is_prerelease(v: str, eco: Ecosystem) -> bool:
    if eco == Ecosystem.PYPI:
        try:
            return Version(v).is_prerelease
        except InvalidVersion:
            return True
    m = _SEMVER.match(v.strip())
    # Go pseudo-versions (v0.0.0-20210101-abcdef) carry a prerelease part too.
    return bool(m and m.group(4)) or not m


def major_minor(v: str, eco: Ecosystem) -> tuple[int, int, int]:
    if eco == Ecosystem.PYPI:
        try:
            r = Version(v).release + (0, 0, 0)
            return r[0], r[1], r[2]
        except InvalidVersion:
            pass
    nums = [int(n) for n in re.findall(r"\d+", v)[:3]] + [0, 0, 0]
    return nums[0], nums[1], nums[2]


def upgrade_kind(old: str, new: str, eco: Ecosystem) -> str:
    try:
        o, n = major_minor(old, eco), major_minor(new, eco)
    except Exception:
        return "unknown"
    if o[0] >= 2000 and n[0] >= 2000:
        return "calver"   # year.month versions (certifi, pytz): a new year is not an API break
    if n[0] != o[0]:
        return "major"
    # For 0.x semver a minor bump is allowed to break.
    if o[0] == 0 and eco != Ecosystem.PYPI and n[1] != o[1]:
        return "major"
    if n[1] != o[1]:
        return "minor"
    return "patch"


def in_range(installed: str, events: list[dict], eco: Ecosystem) -> tuple[bool, str | None]:
    """Walk an OSV ECOSYSTEM/SEMVER range. Returns (affected, fixed_version).

    OSV ranges are a sorted list of introduced / fixed / last_affected events.
    A version is affected if it is >= some introduced and < the following fixed
    (or <= last_affected). Events in a range are not guaranteed sorted, so sort
    them first: an unsorted range is how a newer version gets reported as safe.
    """
    def ev_ver(e: dict) -> str:
        return next(iter(e.values()))

    normal = [e for e in events if any(k in e for k in ("introduced", "fixed", "last_affected"))]
    normal.sort(key=cmp_to_key(lambda a, b: compare(
        "0" if ev_ver(a) == "0" else ev_ver(a), "0" if ev_ver(b) == "0" else ev_ver(b), eco)))
    introduced: str | None = None
    for ev in normal:
        if "introduced" in ev:
            introduced = ev["introduced"]
        elif introduced is not None and "fixed" in ev:
            lo = introduced == "0" or compare(installed, introduced, eco) >= 0
            if lo and compare(installed, ev["fixed"], eco) < 0:
                return True, ev["fixed"]
            introduced = None
        elif introduced is not None and "last_affected" in ev:
            lo = introduced == "0" or compare(installed, introduced, eco) >= 0
            if lo and compare(installed, ev["last_affected"], eco) <= 0:
                return True, None
            introduced = None
    if introduced is not None:
        lo = introduced == "0" or compare(installed, introduced, eco) >= 0
        if lo:
            return True, None
    return False, None
