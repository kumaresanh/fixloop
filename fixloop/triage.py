"""FIND (incidents): why did these tests fail?

Inputs are facts only: the failing tests' output, which package versions
changed, and which source files changed. Every hypothesis carries the exact
lines it rests on, and its confidence is computed from how many independent
facts agree — not asserted by a model (RunLore's groundedness rule). A
failure no fact explains is reported as unexplained, never forced onto the
upgrade.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from . import codemods
from .manifests import norm_py
from .models import Hypothesis, TestRun

# import name -> distribution, for the common cases where they differ
MODULE_TO_DIST = {
    "yaml": "pyyaml", "jwt": "pyjwt", "pil": "pillow", "bs4": "beautifulsoup4", "sklearn": "scikit-learn",
    "dateutil": "python-dateutil", "crypto": "pycryptodome", "attr": "attrs", "openssl": "pyopenssl",
    "google.protobuf": "protobuf", "dotenv": "python-dotenv", "magic": "python-magic", "git": "gitpython",
    "jose": "python-jose", "multipart": "python-multipart", "cv2": "opencv-python", "serial": "pyserial",
    "usb": "pyusb", "zmq": "pyzmq", "docx": "python-docx", "socks": "pysocks", "flask_sqlalchemy": "flask-sqlalchemy",
    "flask_wtf": "flask-wtf", "flask_login": "flask-login", "markdown": "markdown", "_pytest": "pytest",
}

_EXC = re.compile(r"^(?:E\s+)?((?:[\w.]+\.)?(?:\w+Error|\w+Exception|Exception|DeprecationWarning|\w+Warning))\b:?\s?(.*)$", re.M)
_FRAME_PY = re.compile(r'File "([^"]+)", line (\d+)(?:, in (\S+))?')
_FRAME_PYTEST = re.compile(r"^((?:[A-Za-z]:)?[^\s:][^:\n]*\.py):(\d+): (?:in \S+|\w+)", re.M)  # C:\ paths too
_IMPORT_FROM = re.compile(r"cannot import name '(\w+)' from '([\w.]+)'")
_NO_MODULE = re.compile(r"No module named '([\w.]+)'")
_NO_ATTR = re.compile(r"module '([\w.]+)' has no attribute '(\w+)'")
_KWARG = re.compile(r"(\w+)\(\) got an unexpected keyword argument '(\w+)'")
_MISSING_ARG = re.compile(r"(\w+)\(\) missing \d+ required positional argument")


@dataclass
class Frame:
    path: str
    line: int
    func: str
    project: bool
    package: str | None    # distribution owning a library frame


def _dist_for_module(mod: str, known: set[str]) -> str | None:
    """Map an import path (werkzeug.urls) to a distribution in `known`."""
    parts = mod.lower().split(".")
    for i in range(len(parts), 0, -1):
        cand = ".".join(parts[:i])
        d = MODULE_TO_DIST.get(cand, cand)
        if norm_py(d) in known:
            return norm_py(d)
    top = norm_py(parts[0])
    return top if top in known else None


def _frames(text: str, repo: Path, known: set[str]) -> list[Frame]:
    out = []
    raw = [(m.group(1), int(m.group(2)), m.group(3) or "") for m in _FRAME_PY.finditer(text)]
    raw += [(m.group(1), int(m.group(2)), "") for m in _FRAME_PYTEST.finditer(text)]
    seen = set()
    repo_s = str(repo.resolve()).replace("\\", "/").lower()
    for path, line, func in raw:
        norm = path.replace("\\", "/")
        if (norm, line) in seen:
            continue
        seen.add((norm, line))
        low = norm.lower()
        lib = "site-packages/" in low or "/lib/python" in low or "dist-packages/" in low
        pkg = None
        if lib:
            after = re.split(r"(?:site|dist)-packages/", norm)[-1]
            pkg = _dist_for_module(after.split("/")[0].removesuffix(".py"), known)
            out.append(Frame(norm, line, func, False, pkg))
            continue
        rel = norm[len(repo_s) + 1:] if low.startswith(repo_s) else norm
        rel = rel.lstrip("./")
        if (repo / rel).exists():
            out.append(Frame(rel, line, func, True, None))
    return out


def _code_at(repo: Path, rel: str, line: int) -> str:
    try:
        lines = (repo / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        return lines[line - 1].strip() if 0 < line <= len(lines) else ""
    except OSError:
        return ""


def triage(run: TestRun, repo: Path, upgrades: dict[str, tuple[str, str]] | None = None,
           changed_files: list[str] | None = None, baseline: TestRun | None = None,
           pinned: set[str] | None = None, coupgraded: set[str] | None = None) -> list[Hypothesis]:
    """Ranked hypotheses for the failures in `run`.

    upgrades: normalised package -> (old, new) versions that changed.
    changed_files: source files changed relative to the last green state.
    baseline: the run before the change; tests failing there are not new.
    pinned: every pinned dependency, so library frames can be attributed.
    """
    upgrades = {norm_py(k): v for k, v in (upgrades or {}).items()}
    known = set(upgrades)
    every = known | {norm_py(p) for p in (pinned or set())}
    co = {norm_py(c) for c in (coupgraded or set())}
    changed_files = changed_files or []
    new_failures = (run.failed | run.errors) - ((baseline.failed | baseline.errors) if baseline else set())
    if not new_failures and run.ran:
        return []
    texts = [run.messages.get(t, "") for t in sorted(new_failures)] or [run.output_tail]
    if not run.ran and not run.messages:   # nothing per-test: the whole log is the evidence
        texts = [run.output_tail]
    elif not run.ran:                       # collection errors: junit still has each traceback
        texts = list(run.messages.values())
    blob = "\n".join(texts)

    groups: dict[str, dict] = {}
    for t in texts:
        exc = _EXC.findall(t)
        exc_type, exc_msg = (exc[-1] if exc else ("", ""))
        key = (exc_type + ": " + exc_msg)[:200] if exc_type else t.strip().splitlines()[-1][:200] if t.strip() else "unknown"
        g = groups.setdefault(key, {"count": 0, "text": t, "type": exc_type, "msg": exc_msg})
        g["count"] += 1

    hyps: list[Hypothesis] = []
    for key, g in sorted(groups.items(), key=lambda kv: -kv[1]["count"]):
        hyps.append(_explain(g, repo, upgrades, known, changed_files, len(new_failures) or len(texts), every, co))

    if not run.ran and re.search(r"install|resolution|environment", run.note or ""):
        # the environment never built: the resolver output IS the evidence
        hyps.insert(0, _install_failure(run, upgrades))
    # One hypothesis per cause: merge those that name the same package+location.
    merged: dict[tuple, Hypothesis] = {}
    for h in hyps:
        k = (h.package, h.location, h.cause.split(":")[0])
        if k in merged:
            merged[k].evidence = list(dict.fromkeys(merged[k].evidence + h.evidence))[:8]
            merged[k].confidence = max(merged[k].confidence, h.confidence)
        else:
            merged[k] = h
    return sorted(merged.values(), key=lambda h: -h.confidence)


def _install_failure(run: TestRun, upgrades) -> Hypothesis:
    tail = run.output_tail
    ev = [l.strip() for l in tail.splitlines()
          if re.search(r"(conflict|incompatible|requires|depends on|No solution|cannot be satisfied|ResolutionImpossible|unsatisfiable|error:)", l, re.I)][:6]
    pkgs = [p for p in upgrades if re.search(rf"\b{re.escape(p)}\b", tail, re.I)]
    conf = 0.85 if ev and pkgs else 0.6 if ev else 0.3
    return Hypothesis(
        cause=f"environment: {run.note}" + (f" involving {', '.join(pkgs)}" if pkgs else ""),
        confidence=conf, evidence=ev or [tail.strip().splitlines()[-1][:300] if tail.strip() else run.note],
        package=pkgs[0] if pkgs else None,
        suggested_fix="upgrade the packages that pin the old version together with it, or pick a target "
                      "version compatible with the rest of the dependency set")


def _explain(g: dict, repo: Path, upgrades, known, changed_files, n_fail, every=None, co=frozenset()) -> Hypothesis:
    text, exc_type, msg = g["text"], g["type"], g["msg"]
    frames = _frames(text, repo, every or known)
    proj = [f for f in frames if f.project]
    libs = [f for f in frames if not f.project and f.package]
    evidence: list[str] = []
    if exc_type:
        evidence.append(f"{exc_type}: {msg}".strip()[:300])

    pkg = None
    inside = False      # the error is raised in the upgraded package's own code
    signals = 0.0
    m = _IMPORT_FROM.search(text) or _NO_ATTR.search(text)
    if m:
        pkg = _dist_for_module(m.group(2) if m.re is _IMPORT_FROM else m.group(1), known)
        if pkg:
            signals += 0.45
            evidence.append(f"the failing name belongs to {pkg}, which changed {upgrades[pkg][0]} -> {upgrades[pkg][1]}")
    m2 = _NO_MODULE.search(text)
    if not pkg and m2:
        pkg = _dist_for_module(m2.group(1), known)
        if pkg:
            signals += 0.4
            evidence.append(f"module {m2.group(1)} is gone after {pkg} {upgrades[pkg][0]} -> {upgrades[pkg][1]}")
    if not pkg and libs:
        # deepest library frame of a package that changed
        changed_libs = [f for f in libs if f.package in known]
        if changed_libs:
            pkg = changed_libs[-1].package
            signals += 0.35
            evidence.append(f"exception raised inside {pkg} ({changed_libs[-1].path.split('site-packages/')[-1]}:{changed_libs[-1].line}), "
                            f"which changed {upgrades[pkg][0]} -> {upgrades[pkg][1]}")
            inside = True
    if (km := _KWARG.search(text) or _MISSING_ARG.search(text)) and pkg:
        signals += 0.1
        evidence.append(f"call signature changed: {km.group(0)}")

    location = None
    if proj:
        # The project frame closest to the error that is not a test helper
        # deeper than the library call is the call site to change.
        site = proj[-1]
        location = f"{site.path}:{site.line}"
        code = _code_at(repo, site.path, site.line)
        evidence.append(f"call site {location}: {code}" if code else f"call site {location}")
        signals += 0.15
        if site.path in changed_files:
            signals += 0.25
            evidence.append(f"{site.path} was changed since the last green run")

    cms = codemods.relevant(upgrades, text) if (pkg or not upgrades) else []
    fix_hint = None
    if cms:
        cm, why = cms[0]
        if cm.package == "python":
            # An interpreter change is context, not a package to blame; and a
            # codemod only helps when the offending import is in project code.
            evidence.append(f"known interpreter change {cm.id}: {cm.why}")
            if location and not libs:
                fix_hint = f"apply codemod {cm.id}: {cm.why}"
        else:
            signals += 0.15
            evidence.append(f"known breaking change {cm.id}: {cm.why} ({why})")
            fix_hint = f"apply codemod {cm.id}: {cm.why}"
            pkg = pkg or norm_py(cm.package)

    if g["count"] > 1:
        signals += min(0.1, 0.03 * g["count"])
        evidence.append(f"same error in {g['count']} of {n_fail} failing tests")

    via = None
    stale = None
    if pkg and libs:
        raiser = libs[-1].package
        # a co-upgraded library can still be the one that breaks (its first rung was not enough)
        if raiser and raiser != pkg and (raiser not in known or raiser in co):
            via = raiser
            evidence.append(f"the break is inside {raiser} (not upgraded), which uses the old {pkg} API "
                            f"({libs[-1].path.split('site-packages/')[-1]}:{libs[-1].line})")
            fix_hint = fix_hint or f"co-upgrade {raiser} to a release that supports {pkg} {upgrades[pkg][1]}"
    elif not pkg and libs and libs[-1].package:
        # No upgraded package is implicated, but the error comes from inside a
        # pinned library: that library is too old for this interpreter or for
        # the rest of the new dependency set (e.g. collections.Callable on 3.10+).
        raiser, fr = libs[-1].package, libs[-1]
        where = f"{fr.path.split('site-packages/')[-1]}:{fr.line}"
        if raiser in known and raiser not in co:
            pkg, inside = raiser, True
            evidence.append(f"raised inside {raiser} ({where}), which changed {upgrades[raiser][0]} -> {upgrades[raiser][1]}")
            signals += 0.3
        else:
            via = stale = raiser
            signals += 0.25
            evidence.append(f"raised inside pinned library {raiser} ({where}); no upgraded package is involved, "
                            f"so {raiser} itself is incompatible with this interpreter or the new dependency set")
            fix_hint = f"co-upgrade {raiser} to a release that works here"
    if stale:
        cause = f"pinned library {stale} is incompatible here: {exc_type} {msg}".strip()
        conf = min(0.8, 0.2 + signals)
    elif pkg:
        old, new = upgrades.get(pkg, ("?", "?"))
        cause = f"breaking change in {pkg} {old} -> {new}: {exc_type or 'error'} {msg}".strip()
        conf = min(0.95, 0.15 + signals)
    elif location and any(location.startswith(f) for f in changed_files):
        cause = f"regression in changed code at {location}: {exc_type} {msg}".strip()
        conf = min(0.9, 0.2 + signals)
    else:
        cause = f"unexplained failure: {exc_type} {msg}".strip()
        conf = min(0.35, 0.1 + signals / 3)   # nothing ties it to a change → stay low
    return Hypothesis(cause=cause[:300], confidence=round(conf, 2), evidence=evidence[:8],
                      location=location, package=pkg, suggested_fix=fix_hint, via=via, inside=inside and not via)


def unexplained(hyps: list[Hypothesis]) -> bool:
    return not hyps or all(h.cause.startswith("unexplained") for h in hyps)
