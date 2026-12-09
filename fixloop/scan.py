"""FIND: dependencies → advisories → one Finding per vulnerable package, with a
target version that is (a) published, (b) clears every fixable advisory on
the package, and (c) is the smallest such release, to minimise breakage."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from . import osv, registry, versions
from .manifests import discover, norm_py
from .models import Dependency, Ecosystem, Finding

MAX_CANDIDATES = 400   # one OSV batch; small caps miss the first clean release (certifi)


def _group_key(d: Dependency) -> tuple:
    name = norm_py(d.name) if d.ecosystem == Ecosystem.PYPI else d.name
    return (d.ecosystem, name, d.version)


def scan(root: Path, deps: list[Dependency] | None = None) -> tuple[list[Finding], list[Dependency]]:
    """Returns (findings, unpinned_deps). Unpinned deps are reported, not guessed."""
    deps = discover(root) if deps is None else deps
    unpinned = [d for d in deps if not d.pinned and d.direct]
    adv = osv.advisories(deps)

    # The same package@version can appear in requirements.txt AND a lockfile;
    # it is one finding. Prefer the direct, line-numbered declaration so the
    # fix edits the file a person actually maintains.
    grouped: dict[tuple, list[Dependency]] = defaultdict(list)
    for d in adv:
        grouped[_group_key(d)].append(d)
    findings = []
    for _, ds in grouped.items():
        ds.sort(key=lambda d: (not d.direct, d.line is None, d.manifest))
        findings.append(Finding(dep=ds[0], advisories=adv[ds[0]]))
    choose_targets(findings)
    findings.sort(key=lambda f: (["CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN"].index(f.max_severity), f.dep.name))
    return findings, unpinned


def choose_targets(findings: list[Finding]) -> None:
    for f in findings:
        eco, cur = f.dep.ecosystem, f.dep.version
        fixable = [a.fixed_in for a in f.advisories if a.fixed_in]
        unfixable = {a.id for a in f.advisories if not a.fixed_in}
        if not fixable:
            f.target_reason = "no advisory on this package lists a fixed version"
            continue
        required = versions.sort(fixable, eco)[-1]
        cands = registry.candidates_at_or_above(f.dep.name, eco, required, cur)[:MAX_CANDIDATES]
        if not cands:
            f.target_version = required
            f.target_reason = (f"advisories require >= {required}; release list unavailable, "
                               "so the version is unconfirmed")
            f.upgrade_kind = versions.upgrade_kind(cur, required, eco)
            continue
        ids = osv.query_ids([(f.dep.name, v, eco) for v in cands])
        chosen = None
        for v, vids in zip(cands, ids):
            remaining = set(vids) - unfixable
            # An alias of an unfixable advisory is the same advisory.
            remaining = {r for r in remaining if not _alias_of(r, unfixable)}
            if not remaining:
                chosen = v
                break
        if chosen is None:
            f.target_reason = (f"every published release from {cands[0]} up to the latest ({cands[-1]}) "
                               "still has an advisory; no safe version exists yet")
            continue
        f.target_version = chosen
        f.upgrade_kind = versions.upgrade_kind(cur, chosen, eco)
        note = f"smallest published release >= {required} with no remaining advisory"
        if chosen != required:
            note += f" ({required} itself is unpublished or still affected)"
        if unfixable:
            note += f"; {len(unfixable)} advisory(ies) have no fix yet: {', '.join(sorted(unfixable))}"
        f.target_reason = note


def _alias_of(vid: str, ids: set[str]) -> bool:
    if not ids:
        return False
    rec = osv.get_vuln(vid) or {}
    return bool(set(rec.get("aliases", []) or []) & ids)
