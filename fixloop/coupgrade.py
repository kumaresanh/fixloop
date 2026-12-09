"""Co-upgrades: the security upgrade is right, but another pinned package
must move with it.

Two real shapes (about 1 in 8 upgrades break something, per GitLab):
  * the resolver refuses: "X==a depends on Y>=b and you require Y==c";
  * it installs, then a pinned library calls an API the upgrade removed
    (Flask 2.2 importing werkzeug.urls.url_quote after Werkzeug 3.0).

Candidates come from the package's published releases; whether one works is
decided only by running the tests, never by trusting declared metadata
(Flask 2.2.5 declares Werkzeug>=2.2.2 yet breaks on 3.0).
"""

from __future__ import annotations

import re

from packaging.specifiers import InvalidSpecifier, SpecifierSet

from . import osv, registry, versions
from .manifests import norm_py
from .models import Dependency, Ecosystem

PY = Ecosystem.PYPI

# uv:  "Because flask==3.1.3 depends on werkzeug>=3.1 and you require werkzeug==3.0.1, ..."
# pip: "flask 3.1.3 depends on Werkzeug>=3.1"  /  "The conflict is caused by: ..."
_UV = re.compile(r"(?:Because )?([A-Za-z0-9._-]+)(?:[=<>~!]=?[\w.*]+)? depends on ([A-Za-z0-9._-]+)\s*((?:[<>=!~]=?[^\s,]+,?)+)"
                 r".{0,200}?you require \2==([^\s,]+)", re.I | re.S)
_PIP = re.compile(r"([A-Za-z0-9._-]+) [\d.]+\w* depends on ([A-Za-z0-9._-]+)\s*((?:[<>=!~]=?[^\s,]+,?)+)", re.I)


def conflicts(output: str) -> list[tuple[str, str, str]]:
    """(dependent, depended-on package, required specifier) triples the
    resolver says are unmet. Either side may be the one that should move."""
    out = []
    flat = re.sub(r"\s+", " ", output)
    for m in _UV.finditer(flat):
        out.append((norm_py(m.group(1)), norm_py(m.group(2)), m.group(3).rstrip(",")))
    for m in _PIP.finditer(flat):
        out.append((norm_py(m.group(1)), norm_py(m.group(2)), m.group(3).rstrip(",")))
    return list(dict.fromkeys(out))


def newest_clean(dep: Dependency) -> str | None:
    """Newest clean release: for a dependent whose old pin blocks a needed
    upgrade, the newest release is the one most likely to accept it."""
    rel = [v for v in registry.candidates_at_or_above(dep.name, PY, dep.version, dep.version) if v != dep.version]
    clean = _clean(dep.name, rel[-10:])
    return clean[-1] if clean else None


def _clean(name: str, versions_: list[str]) -> list[str]:
    """Drop candidates that carry an advisory: a co-upgrade must not add risk."""
    if not versions_:
        return []
    ids = osv.query_ids([(name, v, PY) for v in versions_])
    return [v for v, vids in zip(versions_, ids) if not vids]


def for_spec(dep: Dependency, spec: str) -> str | None:
    """Smallest clean published release of `dep` that satisfies `spec`."""
    try:
        ss = SpecifierSet(spec)
    except InvalidSpecifier:
        return None
    rel = [v for v in registry.candidates_at_or_above(dep.name, PY, dep.version, dep.version)
           if v != dep.version and ss.contains(v, prereleases=False)]
    clean = _clean(dep.name, rel[:15])
    return clean[0] if clean else None


def ladder(dep: Dependency, limit: int = 3) -> list[str]:
    """Releases to try, least disruptive first: newest of the current minor,
    newest of the current major, newest overall."""
    rel = [v for v in registry.candidates_at_or_above(dep.name, PY, dep.version, dep.version) if v != dep.version]
    if not rel:
        return []
    cur = versions.major_minor(dep.version, PY)
    same_minor = [v for v in rel if versions.major_minor(v, PY)[:2] == cur[:2]]
    same_major = [v for v in rel if versions.major_minor(v, PY)[0] == cur[0]]
    picks = []
    for group in (same_minor, same_major, rel):
        if group and group[-1] not in picks:
            picks.append(group[-1])
    return _clean(dep.name, picks)[:limit]
