"""Shared data types. Plain dataclasses so every stage's output can be dumped
to the evidence bundle as JSON without a translation layer."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any


class Ecosystem(str, Enum):
    PYPI = "PyPI"
    NPM = "npm"
    GO = "Go"


@dataclass(frozen=True)
class Dependency:
    name: str
    version: str               # exact installed/pinned version; "" if unknown
    ecosystem: Ecosystem
    manifest: str              # repo-relative path the version was read from
    direct: bool = True        # declared by the project (vs only in a lockfile)
    pinned: bool = True        # exact version known (== / lockfile)
    line: int | None = None
    spec: str = ""             # original specifier text, e.g. "==1.2.3" or "^1.2.3"


@dataclass
class Advisory:
    id: str                    # OSV id (GHSA-..., PYSEC-..., GO-...)
    aliases: list[str]
    summary: str
    severity: str              # CRITICAL/HIGH/MEDIUM/LOW/UNKNOWN
    fixed_in: str | None       # smallest fix for the installed version's range
    withdrawn: bool = False

    @property
    def cves(self) -> list[str]:
        return sorted(a for a in [self.id, *self.aliases] if a.startswith("CVE-"))


@dataclass
class Finding:
    """One vulnerable dependency with every advisory that applies to it."""
    dep: Dependency
    advisories: list[Advisory]
    target_version: str | None = None   # smallest release clearing all advisories
    target_reason: str = ""
    upgrade_kind: str = ""              # patch / minor / major / unknown

    @property
    def key(self) -> str:
        return f"{self.dep.ecosystem.value}:{self.dep.name}"

    @property
    def max_severity(self) -> str:
        order = ["UNKNOWN", "LOW", "MEDIUM", "HIGH", "CRITICAL"]
        return max((a.severity for a in self.advisories), key=order.index, default="UNKNOWN")


@dataclass
class TestRun:
    __test__ = False  # not a pytest class
    ok: bool                      # command exited 0
    ran: bool                     # the suite actually executed (env built, runner found)
    env_ok: bool = False          # dependencies installed (tests may still fail to collect)
    passed: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    skipped: set[str] = field(default_factory=set)
    errors: set[str] = field(default_factory=set)   # collection/setup errors
    output_tail: str = ""
    duration_s: float = 0.0
    command: str = ""
    note: str = ""
    messages: dict[str, str] = field(default_factory=dict)   # test id -> failure text

    @property
    def total(self) -> int:
        return len(self.passed) + len(self.failed) + len(self.errors)

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        for k in ("passed", "failed", "skipped", "errors"):
            d[k] = sorted(d[k])
        return d


@dataclass
class Gate:
    name: str
    passed: bool
    detail: str
    blocking: bool = True        # False → a caveat that lowers the verdict to needs_attention

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Hypothesis:
    cause: str
    confidence: float             # 0..1, already calibrated by evidence count/quality
    evidence: list[str]           # each item quotes a concrete log/diff line
    location: str | None = None   # path:line in the project to change
    package: str | None = None
    suggested_fix: str | None = None
    via: str | None = None        # pinned library (not upgraded) whose code hit the break
    inside: bool = False          # raised inside the upgraded package itself (that release may be broken here)


class Verdict(str, Enum):
    READY = "ready_for_review"
    ATTENTION = "needs_attention"
    BLOCKED = "blocked"
    ESCALATED = "escalated"
    NOTHING_TO_DO = "nothing_to_do"
    BASELINE_RED = "baseline_red"
