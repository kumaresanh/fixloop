"""Which releases actually exist. A "fixed" version from an advisory may be a
prerelease, yanked, or simply never published for this package name; picking
it would produce a manifest nobody can install."""

from __future__ import annotations

import time

import httpx

from . import versions
from .models import Ecosystem
from .osv import _cache_get, _cache_put

TTL = 6 * 3600


def releases(name: str, eco: Ecosystem) -> list[str]:
    cached = _cache_get("rel", f"{eco.value}|{name}", TTL)
    if cached is not None:
        return cached
    out: list[str] = []
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "fixloop/0.1"}) as c:
        for attempt in range(3):
            try:
                if eco == Ecosystem.PYPI:
                    r = c.get(f"https://pypi.org/pypi/{name}/json")
                    if r.status_code == 404:
                        break
                    r.raise_for_status()
                    for v, files in r.json().get("releases", {}).items():
                        if files and not all(f.get("yanked") for f in files):
                            out.append(v)
                elif eco == Ecosystem.NPM:
                    r = c.get(f"https://registry.npmjs.org/{name.replace('/', '%2F')}",
                              headers={"Accept": "application/vnd.npm.install-v1+json"})
                    if r.status_code == 404:
                        break
                    r.raise_for_status()
                    for v, meta in r.json().get("versions", {}).items():
                        if not meta.get("deprecated"):
                            out.append(v)
                elif eco == Ecosystem.GO:
                    path = "".join("!" + ch.lower() if ch.isupper() else ch for ch in name)
                    r = c.get(f"https://proxy.golang.org/{path}/@v/list")
                    if r.status_code in (404, 410):
                        break
                    r.raise_for_status()
                    out = [l.strip() for l in r.text.splitlines() if l.strip()]
                break
            except httpx.HTTPError:
                if attempt == 2:
                    return []   # unknown — caller treats as "cannot confirm"
                time.sleep(1.5 * (attempt + 1))
    out = versions.sort(out, eco)
    _cache_put("rel", f"{eco.value}|{name}", out)
    return out


def candidates_at_or_above(name: str, eco: Ecosystem, minimum: str, current: str) -> list[str]:
    """Stable releases >= minimum, ascending. Prereleases only if the project
    already runs a prerelease (then it opted in)."""
    allow_pre = versions.is_prerelease(current, eco)
    rel = releases(name, eco)
    return [v for v in rel
            if versions.compare(v, minimum, eco) >= 0
            and (allow_pre or not versions.is_prerelease(v, eco))]
