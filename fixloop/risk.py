"""Deterministic checks on the final diff (PR-Agent's idea, aimed at the ways
an automated fix cheats or overreaches): touched files it had no business
touching, weakened tests, added secrets, new dangerous calls, oversized diff."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .guards import FORBIDDEN
from .models import Gate

MAX_CHANGED_LINES = 400

_SECRET = re.compile(r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|private[_-]?key|password|passwd)\b\s*[:=]\s*['\"][^'\"]{6,}['\"]"
                     r"|AKIA[0-9A-Z]{16}|ghp_[A-Za-z0-9]{30,}|xox[baprs]-[A-Za-z0-9-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
_TEST_WEAKEN = re.compile(r"@pytest\.mark\.(skip|xfail)|pytest\.skip\(|unittest\.skip|\.skip\(|\bxit\(|\bxdescribe\(|t\.Skip\(")
_DANGER = re.compile(r"\b(os\.system|subprocess\.(call|run|Popen|check_output)|eval\(|exec\(|pickle\.loads?|marshal\.loads|"
                     r"yaml\.load\((?![^)]*SafeLoader)|verify\s*=\s*False|shell\s*=\s*True|__import__\()")
_SQL = re.compile(r"(?i)\b(DROP\s+(TABLE|DATABASE|SCHEMA)|TRUNCATE\s+TABLE|DELETE\s+FROM\s+\w+\s*;)")
_TESTFILE = re.compile(r"(^|/)(tests?/|test_[^/]*\.py$|[^/]*_test\.(py|go)$|[^/]*\.(spec|test)\.[jt]sx?$)")


@dataclass
class FileDiff:
    path: str
    added: list[str]
    removed: list[str]
    deleted_file: bool = False


def parse_diff(diff: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    cur: FileDiff | None = None
    for line in diff.splitlines():
        if line.startswith("diff --git "):
            m = re.match(r"diff --git a/(.+?) b/(.+)$", line)
            cur = FileDiff(m.group(2) if m else line, [], [])
            files.append(cur)
        elif cur is None:
            continue
        elif line.startswith("deleted file mode"):
            cur.deleted_file = True
        elif line.startswith("+++ ") or line.startswith("--- "):
            continue
        elif line.startswith("+"):
            cur.added.append(line[1:])
        elif line.startswith("-"):
            cur.removed.append(line[1:])
    return files


def check(diff: str, allowed_manifests: set[str]) -> list[Gate]:
    files = parse_diff(diff)
    gates: list[Gate] = []

    bad = [f.path for f in files if FORBIDDEN.search(f.path) and f.path not in allowed_manifests]
    gates.append(Gate("Only expected files changed", not bad,
                      "none outside scope" if not bad else f"touched protected files: {', '.join(bad)}"))

    secrets = [f"{f.path}: {l.strip()[:60]}" for f in files for l in f.added if _SECRET.search(l)]
    gates.append(Gate("No secrets added", not secrets, "none" if not secrets else "; ".join(secrets[:3])))

    weakened = []
    for f in files:
        if not _TESTFILE.search(f.path):
            continue
        if f.deleted_file:
            weakened.append(f"{f.path} deleted")
        weakened += [f"{f.path}: skip added" for l in f.added if _TEST_WEAKEN.search(l)]
        rm_tests = sum(1 for l in f.removed if re.match(r"\s*(async\s+)?def test_|\s*func Test|\s*(it|test)\(", l))
        add_tests = sum(1 for l in f.added if re.match(r"\s*(async\s+)?def test_|\s*func Test|\s*(it|test)\(", l))
        if rm_tests > add_tests:
            weakened.append(f"{f.path}: {rm_tests - add_tests} test function(s) removed")
        # Any removed or rewritten assertion counts: `assert x == y` -> `assert True`
        # keeps the count equal but proves nothing. A dependency fix has no reason
        # to touch what a test asserts.
        rm_assert = [l for l in f.removed if re.search(r"\bassert|expect\(|self\.assert", l)]
        if rm_assert:
            weakened.append(f"{f.path}: {len(rm_assert)} assertion line(s) removed or rewritten")
    gates.append(Gate("Tests not weakened", not weakened, "no tests removed, skipped or loosened"
                      if not weakened else "; ".join(weakened[:4])))

    danger = [f"{f.path}: {l.strip()[:70]}" for f in files for l in f.added if _DANGER.search(l) or _SQL.search(l)]
    gates.append(Gate("No dangerous calls added", not danger, "none" if not danger else "; ".join(danger[:3])))

    total = sum(len(f.added) + len(f.removed) for f in files)
    gates.append(Gate("Diff within size cap", total <= MAX_CHANGED_LINES,
                      f"{total} changed lines (cap {MAX_CHANGED_LINES})", blocking=False))

    # Patterns seen in live model-written fixes that pass tests but lose behaviour.
    # Deterministic, so they do not depend on a (noisy) model reviewer noticing.
    src = [f for f in files if not _TESTFILE.search(f.path) and f.path.endswith(".py")]
    broad = [f"{f.path}: {l.strip()[:60]}" for f in src for l in f.added
             if re.match(r"\s*except\s*(Exception|BaseException)?\s*(as\s+\w+)?\s*:", l)]
    gates.append(Gate("No catch-all exception handler added", not broad,
                      "none" if not broad else "may hide real errors: " + "; ".join(broad[:3]), blocking=False))
    stubs = []
    for f in src:
        for i, l in enumerate(f.added):
            m = re.match(r"\s*def\s+(\w+)\(", l)
            if not m:
                continue
            body = [x.strip() for x in f.added[i + 1:i + 8] if x.strip() and not x.strip().startswith(("#", '"""', "'''"))]
            body = [x for x in body if not re.match(r"^[\w\s,.'`()-]*$", x) or x.startswith(("return", "pass", "..."))]
            if body and re.fullmatch(r"(return( None| \[\]| \{\}| \(\)| ''| \"\"| 0| False)?|pass|\.\.\.)", body[0]):
                stubs.append(f"{f.path}: {m.group(1)}() -> {body[0]}")
    gates.append(Gate("No no-op stub replacing a feature", not stubs,
                      "none" if not stubs else "feature may be silently dropped: " + "; ".join(stubs[:3]), blocking=False))
    return gates
