"""OSV.dev client with an on-disk cache.

querybatch answers "which advisories affect name@version"; full records are
fetched once per id and cached, because range resolution needs them and the
same advisories recur across scans and rescans.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import httpx

from . import versions
from .models import Advisory, Dependency, Ecosystem
from .manifests import norm_py

OSV = os.environ.get("FIXLOOP_OSV_URL", "https://api.osv.dev")
CACHE = Path(os.environ.get("FIXLOOP_CACHE", Path.home() / ".cache" / "fixloop"))
VULN_TTL = 24 * 3600
QUERY_TTL = 6 * 3600


class OsvError(RuntimeError):
    pass


def _cache_get(kind: str, key: str, ttl: int):
    p = CACHE / kind / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")
    if p.exists() and time.time() - p.stat().st_mtime < ttl:
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return None
    return None


def _cache_put(kind: str, key: str, value) -> None:
    p = CACHE / kind / (hashlib.sha256(key.encode()).hexdigest()[:32] + ".json")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(value), encoding="utf-8")
    tmp.replace(p)


def _client() -> httpx.Client:
    return httpx.Client(timeout=30, headers={"User-Agent": "fixloop/0.1"})


def _post(client: httpx.Client, url: str, body: dict) -> dict:
    for attempt in range(4):
        try:
            r = client.post(url, json=body)
            if r.status_code in (429, 500, 502, 503, 504):
                raise httpx.HTTPStatusError("retryable", request=r.request, response=r)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            if attempt == 3:
                raise OsvError(f"OSV request failed: {exc}") from exc
            time.sleep(1.5 * (attempt + 1))
    raise OsvError("unreachable")


def _get(client: httpx.Client, url: str) -> dict | None:
    for attempt in range(4):
        try:
            r = client.get(url)
            if r.status_code == 404:
                return None
            if r.status_code in (429, 500, 502, 503, 504):
                raise httpx.HTTPStatusError("retryable", request=r.request, response=r)
            r.raise_for_status()
            return r.json()
        except (httpx.HTTPError, ValueError) as exc:
            if attempt == 3:
                raise OsvError(f"OSV request failed: {exc}") from exc
            time.sleep(1.5 * (attempt + 1))
    return None


def query_ids(pkgs: list[tuple[str, str, Ecosystem]]) -> list[list[str]]:
    """For each (name, version, eco) return the advisory ids that affect it."""
    results: list[list[str] | None] = [None] * len(pkgs)
    todo: list[int] = []
    for i, (n, v, e) in enumerate(pkgs):
        cached = _cache_get("q", f"{e.value}|{n}|{v}", QUERY_TTL)
        if cached is not None:
            results[i] = cached
        else:
            todo.append(i)
    with _client() as c:
        for start in range(0, len(todo), 500):
            chunk = todo[start:start + 500]
            body = {"queries": [{"package": {"name": pkgs[i][0], "ecosystem": pkgs[i][2].value},
                                 "version": pkgs[i][1]} for i in chunk]}
            data = _post(c, f"{OSV}/v1/querybatch", body)
            rows = data.get("results", [])
            if len(rows) != len(chunk):
                raise OsvError("OSV returned a result list of the wrong length")
            for i, row in zip(chunk, rows):
                ids = [v["id"] for v in row.get("vulns", []) or []]
                token = row.get("next_page_token")
                while token:  # rare: a package with >1000 advisories
                    more = _post(c, f"{OSV}/v1/query", {"package": body["queries"][chunk.index(i)]["package"],
                                                       "version": pkgs[i][1], "page_token": token})
                    ids += [v["id"] for v in more.get("vulns", []) or []]
                    token = more.get("next_page_token")
                results[i] = ids
                n, v, e = pkgs[i]
                _cache_put("q", f"{e.value}|{n}|{v}", ids)
    return [r or [] for r in results]


def get_vuln(vid: str, client: httpx.Client | None = None) -> dict | None:
    cached = _cache_get("v", vid, VULN_TTL)
    if cached is not None:
        return cached or None
    own = client is None
    client = client or _client()
    try:
        rec = _get(client, f"{OSV}/v1/vulns/{vid}")
    finally:
        if own:
            client.close()
    _cache_put("v", vid, rec or {})
    return rec


def _same_pkg(a: str, b: str, eco: Ecosystem) -> bool:
    if eco == Ecosystem.PYPI:
        return norm_py(a) == norm_py(b)
    return a == b


def severity_of(rec: dict) -> str:
    db = rec.get("database_specific") or {}
    s = str(db.get("severity", "")).upper()
    if s in ("CRITICAL", "HIGH", "MEDIUM", "MODERATE", "LOW"):
        return "MEDIUM" if s == "MODERATE" else s
    for aff in rec.get("affected", []):
        es = str((aff.get("ecosystem_specific") or {}).get("severity", "")).upper()
        if es in ("CRITICAL", "HIGH", "MEDIUM", "MODERATE", "LOW"):
            return "MEDIUM" if es == "MODERATE" else es
    for sev in rec.get("severity", []) or []:
        score = sev.get("score", "")
        if sev.get("type") == "CVSS_V3" and isinstance(score, str):
            return _cvss3_bucket(score)
    return "UNKNOWN"


def _cvss3_bucket(vector: str) -> str:
    """Base score from a CVSS:3.x vector (spec formula) → severity bucket."""
    import math
    m = dict(p.split(":", 1) for p in vector.split("/")[1:] if ":" in p)
    try:
        av = {"N": .85, "A": .62, "L": .55, "P": .2}[m["AV"]]
        ac = {"L": .77, "H": .44}[m["AC"]]
        ui = {"N": .85, "R": .62}[m["UI"]]
        changed = m["S"] == "C"
        pr = {"N": .85, "L": .68 if changed else .62, "H": .5 if changed else .27}[m["PR"]]
        cia = [{"H": .56, "L": .22, "N": 0}[m[k]] for k in ("C", "I", "A")]
    except KeyError:
        return "UNKNOWN"
    iss = 1 - (1 - cia[0]) * (1 - cia[1]) * (1 - cia[2])
    impact = 7.52 * (iss - .029) - 3.25 * (iss - .02) ** 15 if changed else 6.42 * iss
    expl = 8.22 * av * ac * pr * ui
    if impact <= 0:
        score = 0.0
    else:
        raw = min(1.08 * (impact + expl), 10) if changed else min(impact + expl, 10)
        score = math.ceil(raw * 10 - 1e-9) / 10
    return "CRITICAL" if score >= 9 else "HIGH" if score >= 7 else "MEDIUM" if score >= 4 else "LOW" if score > 0 else "UNKNOWN"


def advisory_for(rec: dict, dep: Dependency) -> Advisory | None:
    """Build an Advisory for `dep` from a full OSV record, or None if the record
    does not actually cover this package/version (defensive: querybatch is
    trusted for detection, but a mismatch here means we must not invent a fix)."""
    eco = dep.ecosystem
    fixed_candidates: list[str] = []
    affected = False
    for aff in rec.get("affected", []):
        pkg = aff.get("package", {})
        if pkg.get("ecosystem", "").split(":")[0] != eco.value or not _same_pkg(pkg.get("name", ""), dep.name, eco):
            continue
        if dep.version in (aff.get("versions") or []):
            affected = True
        for rng in aff.get("ranges", []):
            if rng.get("type") not in ("ECOSYSTEM", "SEMVER"):
                continue
            hit, fixed = versions.in_range(dep.version, rng.get("events", []), eco)
            if hit:
                affected = True
                if fixed:
                    fixed_candidates.append(fixed)
    if not affected:
        return None
    fixed = versions.sort(fixed_candidates, eco)[0] if fixed_candidates else None
    return Advisory(
        id=rec["id"],
        aliases=list(rec.get("aliases", []) or []),
        summary=(rec.get("summary") or rec.get("details", "")[:160]).strip(),
        severity=severity_of(rec),
        fixed_in=fixed,
        withdrawn=bool(rec.get("withdrawn")),
    )


def advisories(deps: list[Dependency]) -> dict[Dependency, list[Advisory]]:
    """Advisories per pinned dependency, de-duplicated across aliases
    (one GHSA and its PYSEC twin are one problem, not two)."""
    pinned = [d for d in deps if d.pinned and d.version]
    uniq = list(dict.fromkeys((d.name, d.version, d.ecosystem) for d in pinned))
    ids_per = dict(zip(uniq, query_ids(uniq)))
    out: dict[Dependency, list[Advisory]] = {}
    with _client() as c:
        for d in pinned:
            ids = ids_per.get((d.name, d.version, d.ecosystem), [])
            advs: list[Advisory] = []
            seen: set[str] = set()
            for vid in ids:
                if vid in seen:
                    continue
                rec = get_vuln(vid, c)
                if not rec:
                    continue
                adv = advisory_for(rec, d)
                if adv is None or adv.withdrawn:
                    continue
                names = {adv.id, *adv.aliases}
                if names & seen:
                    # alias twin: keep the larger fix requirement of the two
                    for other in advs:
                        if names & {other.id, *other.aliases}:
                            if adv.fixed_in and (not other.fixed_in or versions.compare(adv.fixed_in, other.fixed_in, d.ecosystem) > 0):
                                other.fixed_in = adv.fixed_in
                            other.aliases = sorted(set(other.aliases) | names - {other.id})
                    seen |= names
                    continue
                seen |= names
                advs.append(adv)
            if advs:
                out[d] = advs
    return out
