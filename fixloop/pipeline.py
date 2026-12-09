"""The loop: FIND → FIX → VERIFY → (retry | co-upgrade | salvage | escalate) → APPROVE.

Control flow lives here, in code. Models are consulted at two points and
their output is validated before use; they never choose the next step.

Order of repair strategies inside one attempt, cheapest and most certain first:
  resolve   dry-run the resolver; co-upgrade pinned packages it demands
  codemod   known breaking change with a mechanical fix
  kb        an adaptation a human accepted before
  co-upgrade a pinned library broke on the new version: move it too
  llm       guarded edits to the files the failure names
If the full set still fails, salvage the largest subset that verifies.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import codemods, coupgrade, gitutil, kb, llm, osv, report, risk, triage, verdict, versions
from .audit import AuditLog
from .edits import Edit, EditError, apply_edits
from .guards import editable
from .manifests import BumpError, bump, discover, norm_py
from .models import Dependency, Ecosystem, Finding, Gate, Hypothesis, TestRun, Verdict
from .runner import RepoSpec, Runner
from .scan import scan

RUNS_DIR = Path.home() / ".fixloop" / "runs"
import os as _os
MAX_LOOPS = int(_os.environ.get("FIXLOOP_MAX_LOOPS", "12"))   # test cycles for the full set
SALVAGE_LOOPS = 6      # test cycles for each salvage subset
MAX_SALVAGE = 8        # risky upgrades tried one by one on top of the safe set
RESOLVE_ROUNDS = 25    # dry-run resolutions (seconds each) per set


@dataclass
class Attempt:
    n: int
    strategy: str
    detail: str
    tests: dict | None = None  # summary of the verification run that followed


@dataclass
class SetResult:
    """Outcome of trying one set of upgrades from a clean baseline."""
    ok: bool = False
    active: list = field(default_factory=list)
    after: TestRun | None = None
    label: str = ""
    diff: str = ""
    coupgrades: list = field(default_factory=list)
    codemods: list = field(default_factory=list)
    llm_edits: list = field(default_factory=list)
    hypotheses: list = field(default_factory=list)
    culprits: list = field(default_factory=list)
    reason: str = ""


@dataclass
class RunResult:
    run_id: str
    workdir: Path
    repo: Path
    verdict: Verdict = Verdict.ESCALATED
    reasons: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    fixed: list[Finding] = field(default_factory=list)
    escalated: list[tuple[Finding, str]] = field(default_factory=list)
    unpinned: list[Dependency] = field(default_factory=list)
    gates: list[Gate] = field(default_factory=list)
    baseline: TestRun | None = None
    after: TestRun | None = None
    diff: str = ""
    hypotheses: list[Hypothesis] = field(default_factory=list)
    attempts: list[Attempt] = field(default_factory=list)
    review: dict | None = None
    codemods_applied: list[str] = field(default_factory=list)
    coupgrades: list[dict] = field(default_factory=list)
    llm_edits: list[dict] = field(default_factory=list)
    advisories_before: dict = field(default_factory=dict)
    advisories_after: dict = field(default_factory=dict)
    caveats: list[str] = field(default_factory=list)
    progress: dict = field(default_factory=dict)   # how far the full set got, when it did not verify
    duration_s: float = 0.0


def _summary(t: TestRun | None) -> dict | None:
    if t is None:
        return None
    return {"ran": t.ran, "ok": t.ok, "passed": len(t.passed), "failed": len(t.failed),
            "errors": len(t.errors), "skipped": len(t.skipped), "note": t.note}


def tests_hold(baseline: TestRun, after: TestRun) -> tuple[bool, list[str]]:
    """Did every test that passed before still pass?"""
    if not after.ran:
        return False, [f"tests did not run: {after.note}"]
    if not baseline.ran:
        broken = sorted(after.failed | after.errors)
        return not broken, broken
    broken = sorted(baseline.passed - after.passed)
    return not broken, broken


class Pipeline:
    def __init__(self, repo: Path, *, workroot: Path | None = None, model: llm.Model | None = None,
                 reviewer: llm.Model | None = None,
                 max_llm_attempts: int = 2, max_model_calls: int = 6, spec: RepoSpec | None = None, only: list[str] | None = None,
                 findings: list[Finding] | None = None, use_kb: bool = True, log=print):
        self.src = Path(repo).resolve()
        stamp = time.strftime("%Y%m%d-%H%M%S")
        self.run_id = f"{self.src.name}-{stamp}-{hashlib.sha1(str(time.time()).encode()).hexdigest()[:6]}"
        self.workdir = Path(workroot or RUNS_DIR / self.run_id)
        self.repo = self.workdir / "repo"
        self.model = model
        self.reviewer = reviewer or model     # a different model family gives a more independent review
        self.max_llm = max_llm_attempts
        self.max_model_calls = max_model_calls   # hard cap per run, across salvage attempts (cost control)
        self.model_calls = 0
        self.spec = spec
        self.only = {norm_py(o) for o in only} if only else None
        self.preset_findings = findings
        self.use_kb = use_kb
        self.log = log
        self.last_label = ""
        self._last_after: TestRun | None = None

    # ------------------------------------------------------------------ run
    def run(self) -> RunResult:
        t0 = time.monotonic()
        self.workdir.mkdir(parents=True, exist_ok=True)
        audit = AuditLog(self.workdir / "audit.jsonl")
        res = RunResult(self.run_id, self.workdir, self.src)
        self.base_rev = gitutil.snapshot(self.src, self.repo)
        audit.write("prepare", source=str(self.src), baseline_commit=self.base_rev)

        # ---- FIND
        self.log("find: scanning dependencies against OSV")
        if self.preset_findings is not None:
            findings, unpinned = self.preset_findings, []
        else:
            findings, unpinned = scan(self.repo)
        if self.only:
            findings = [f for f in findings if norm_py(f.dep.name) in self.only]
        res.findings, res.unpinned = findings, unpinned
        audit.write("find", findings=[_finding_json(f) for f in findings],
                    unpinned=[f"{d.manifest}:{d.name}{d.spec}" for d in unpinned])
        active = []
        for f in findings:
            if not f.target_version:
                res.escalated.append((f, f.target_reason or "no fixed version"))
            else:
                active.append(f)
        if not active:
            res.verdict = Verdict.NOTHING_TO_DO if not findings else Verdict.ESCALATED
            res.reasons = ["no vulnerable pinned dependencies found"] if not findings else \
                ["no finding has a safe target version"]
            return self._finish(res, audit, t0)

        spec = self.spec or RepoSpec.load(self.repo, active[0].dep.ecosystem)
        self.runner = Runner(spec, self.workdir)

        # ---- baseline
        self.log("verify: running baseline tests")
        baseline = self.runner.run(self.repo, "baseline")
        res.baseline = baseline
        audit.write("baseline", tests=_summary(baseline))
        before_installed = self.runner.installed("baseline")

        # ---- FIX / VERIFY
        res.after = self._fix_loop(active, baseline, res, audit)

        # ---- final evidence
        res.diff = gitutil.diff(self.repo, self.base_rev)
        res.gates = self._gates(res, baseline, res.after, before_installed)
        res.verdict, res.reasons = verdict.compute(res.gates, None, res.caveats)
        if not res.fixed:
            res.verdict = Verdict.ESCALATED
            res.reasons = ["no finding could be fixed and verified"] + res.reasons
            if not baseline.ran or (baseline.failed | baseline.errors) and not baseline.passed:
                first = next((l.strip() for l in (baseline.output_tail or "").splitlines()
                              if re.search(r"Error|error:", l)), baseline.note)
                res.verdict = Verdict.BASELINE_RED
                res.reasons.insert(0, "the project's own tests do not pass BEFORE any change "
                                      f"({baseline.note or 'all failing'}: {first[:200]}); a fix cannot be proven "
                                      "against a red baseline. Repair the environment (interpreter, old pins) first.")

        if self.reviewer and res.fixed and res.verdict != Verdict.BLOCKED:
            try:
                res.review = llm.review(self.reviewer, report.markdown(res))
                res.review["by"] = getattr(self.reviewer, "name", "model")
                res.verdict, res.reasons = verdict.compute(res.gates, res.review, res.caveats)
                audit.write("review", **res.review)
            except (llm.ModelUnavailable, ValueError) as exc:
                res.caveats.append(f"adversarial review skipped: {exc}")
                audit.write("review", skipped=str(exc))
        return self._finish(res, audit, t0)

    # ----------------------------------------------------------- fix loop
    def _apply_bumps(self, active: list[Finding], failed: dict) -> list[Finding]:
        applied = []
        for f in active:
            try:
                files = bump(self.repo, f.dep, f.target_version)
                applied.append(f)
                self.log(f"fix: {f.dep.name} {f.dep.version} -> {f.target_version} in {', '.join(files)}")
            except BumpError as exc:
                failed[norm_py(f.dep.name)] = str(exc)
        return applied

    def _fix_loop(self, active: list[Finding], baseline: TestRun, res: RunResult, audit: AuditLog) -> TestRun:
        """Try the whole set; if it cannot be made to work, salvage the largest
        subset that verifies: low-risk upgrades together, then each risky one
        on top, one at a time. Only a verified state is ever kept."""
        self.pinned = {norm_py(d.name): d for d in discover(self.repo) if d.pinned and d.direct}
        self.learned: dict[str, dict] = {}   # co-upgrades found necessary in any attempt
        failed: dict[str, str] = {}
        best = self._attempt(active, baseline, res, audit, MAX_LOOPS, "all", failed)
        if not best.ok:
            blocker = best.hypotheses[0] if best.hypotheses else None
            res.progress = {
                "cycles": sum(1 for a in res.attempts if a.strategy.startswith("[all]")),
                "repaired": [a.detail for a in res.attempts if a.strategy.startswith("[all]")
                             and a.strategy.split("] ")[-1] in ("co-upgrade", "codemod", "climb", "kb", "llm")],
                "blocker": blocker.__dict__ if blocker else None,
            }
        if not best.ok and len(active) > 1:
            self.log("salvage: the full set does not verify; keeping the largest subset that does")
            risky = {norm_py(f.dep.name) for f in active if f.upgrade_kind == "major"} | set(best.culprits)
            safe = [f for f in active if norm_py(f.dep.name) not in risky and norm_py(f.dep.name) not in failed]
            kept: list[Finding] = []
            best = SetResult()
            if safe:
                st = self._attempt(safe, baseline, res, audit, SALVAGE_LOOPS, "low-risk", failed)
                if st.ok:
                    kept, best = st.active, st
            rest = [f for f in active if f not in kept and norm_py(f.dep.name) not in failed]
            for f in rest[:MAX_SALVAGE]:
                st = self._attempt(kept + [f], baseline, res, audit, SALVAGE_LOOPS, f"+{f.dep.name}", failed)
                if st.ok:
                    kept, best = st.active, st
                else:
                    failed.setdefault(norm_py(f.dep.name), st.reason or "does not verify together with the others")
            for f in rest[MAX_SALVAGE:]:
                failed.setdefault(norm_py(f.dep.name), "not attempted: salvage budget used up")

        # restore the best verified state (the last attempt may have failed)
        gitutil.reset(self.repo, self.base_rev)
        if best.ok:
            if best.diff:
                patch = gitutil.write_patch(self.workdir / "best.patch", best.diff)
                gitutil.git(self.repo, "apply", "--whitespace=nowarn", str(patch.resolve()))
            res.fixed, res.coupgrades = best.active, best.coupgrades
            res.codemods_applied, res.llm_edits = best.codemods, best.llm_edits
            res.hypotheses = best.hypotheses
            self.last_label = best.label
        fixed = {norm_py(f.dep.name) for f in res.fixed}
        for f in active:
            if norm_py(f.dep.name) not in fixed:
                res.escalated.append((f, failed.get(norm_py(f.dep.name),
                                                    best.reason or "did not verify together with the fixed set")))
        if best.ok:
            return best.after
        return self._last_after or TestRun(ok=False, ran=False, note="no attempt ran")

    def _reapply(self, active: list[Finding], co: list[dict], failed: dict) -> None:
        gitutil.reset(self.repo, self.base_rev)
        self._apply_bumps(active, failed)
        for c in co:
            dep = self.pinned.get(norm_py(c["package"]))
            if dep:
                try:
                    bump(self.repo, dep, c["to"])
                except BumpError:
                    pass

    def _resolve(self, active: list[Finding], res: RunResult, audit: AuditLog, tag: str,
                 co: list[dict], failed: dict) -> list[Finding]:
        """Clear resolver conflicts with co-upgrades before any test run.
        A target that no co-upgrade can accommodate is dropped from this set."""
        for _ in range(RESOLVE_ROUNDS):
            ok, out = self.runner.resolve(self.repo)
            if ok is None or ok:
                return active
            targets = {norm_py(f.dep.name) for f in active}
            moved = False
            for dependent, name, spec in coupgrade.conflicts(out):
                new = None
                if name in self.pinned and name not in targets:
                    new = coupgrade.for_spec(self.pinned[name], spec)
                if (not new or any(norm_py(c["package"]) == name and c["to"] == new for c in co))                         and dependent in self.pinned and dependent not in targets:
                    # the depended-on side must stay (we upgraded it on purpose): move the dependent
                    cand = coupgrade.newest_clean(self.pinned[dependent])
                    if cand and not any(norm_py(c["package"]) == dependent and c["to"] == cand for c in co):
                        name, new, spec = dependent, cand, f" (its old pin blocks {name}{spec})"
                if not new or any(norm_py(c["package"]) == name and c["to"] == new for c in co):
                    continue
                dep = self.pinned[name]
                try:
                    bump(self.repo, dep, new)
                except BumpError:
                    continue
                co[:] = [c for c in co if norm_py(c["package"]) != name]
                why = f"resolver requires {name}{spec}"
                co.append({"package": dep.name, "from": dep.version, "to": new, "why": why})
                res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] co-upgrade",
                                            f"{dep.name} {dep.version} -> {new} ({why})"))
                audit.write("fix", strategy="co-upgrade", set=tag, package=dep.name, to=new, why=why)
                self.log(f"resolve: co-upgrade {dep.name} {dep.version} -> {new} ({why})")
                moved = True
                break
            if moved:
                continue
            # nothing pinned can move to satisfy it: drop the target the resolver names first
            low = out.lower().replace("_", "-")
            named = sorted(((low.find(norm_py(f.dep.name)), f) for f in active
                            if re.search(rf"(?<![\w-]){re.escape(norm_py(f.dep.name))}(?![\w-])", low)),
                           key=lambda t: t[0])
            if not named:
                return active
            blamed = named[0][1]
            because = " ".join(l.strip() for l in out.splitlines() if "because" in l.lower())
            pyneed = re.search(r"Python version \(([\d.]+)\) does not satisfy Python([<>=!~][^ ,]+)", out)
            if pyneed:
                failed[norm_py(blamed.dep.name)] = (f"{blamed.dep.name} {blamed.target_version} needs Python{pyneed.group(2)}, "
                                                   f"but the project environment runs {pyneed.group(1)}: "
                                                   "set a newer interpreter (python = ...) if the project supports it")
            else:
                failed[norm_py(blamed.dep.name)] = "no installable combination with the rest: " + (because or out.strip()[-300:])[:400]
            self.log(f"resolve: {blamed.dep.name} {blamed.target_version} cannot be installed with the rest; dropping it")
            active = [f for f in active if f is not blamed]
            self._reapply(active, co, failed)
            res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] drop",
                                        f"{blamed.dep.name}: no installable combination"))
            if not active:
                return active
        return active

    def _attempt(self, active: list[Finding], baseline: TestRun, res: RunResult, audit: AuditLog,
                 budget: int, tag: str, failed: dict) -> SetResult:
        gitutil.reset(self.repo, self.base_rev)
        st = SetResult()
        active = self._apply_bumps(active, failed)
        targets = {norm_py(f.dep.name) for f in active}
        # Environment repairs learned in earlier attempts apply here too
        # (e.g. a 2017 urllib3 that cannot import on Python 3.10+).
        for k, c in self.learned.items():
            if k not in targets and k in self.pinned:
                try:
                    bump(self.repo, self.pinned[k], c["to"])
                    st.coupgrades.append(dict(c))
                except BumpError:
                    pass
        res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] bump",
                                    ", ".join(f"{f.dep.name}->{f.target_version}" for f in active)
                                    + (f" (+{len(st.coupgrades)} learned co-upgrade(s))" if st.coupgrades else "")))
        active = self._resolve(active, res, audit, tag, st.coupgrades, failed)
        tried_codemods: set[str] = set()
        tried_kb: set[str] = set()
        co_ladders: dict[str, list[str]] = {}
        climb_ladders: dict[str, list[str]] = {}
        llm_used = 0
        for loop in range(1, budget + 1):
            if not active:
                st.reason = st.reason or "nothing left to install in this set"
                break
            label = f"{re.sub(r'[^A-Za-z0-9]+', '-', tag).strip('-')}-{loop}"
            self.log(f"verify [{tag}]: attempt {loop} - install + tests with {len(active)} upgrade(s)")
            after = self.runner.run(self.repo, label)
            self._last_after = after
            res.attempts[-1].tests = _summary(after)
            ok, broken = tests_hold(baseline, after)
            audit.write("verify", set=tag, attempt=loop, holds=ok, broken=broken[:20], tests=_summary(after))
            if ok:
                st.ok, st.active, st.after, st.label = True, active, after, label
                st.diff = gitutil.diff(self.repo, self.base_rev)
                return st
            for c in st.coupgrades:
                self.learned[norm_py(c["package"])] = c

            upgrades = {norm_py(f.dep.name): (f.dep.version, f.target_version) for f in active}
            for c in st.coupgrades:
                upgrades.setdefault(norm_py(c["package"]), (c["from"], c["to"]))
            hyps = triage.triage(after, self.repo, upgrades, gitutil.changed_files(self.repo, self.base_rev),
                                 baseline, set(self.pinned), {c["package"] for c in st.coupgrades})
            st.hypotheses = res.hypotheses = hyps
            audit.write("triage", set=tag, hypotheses=[h.__dict__ for h in hyps])
            blob = after.output_tail + "\n" + "\n".join(after.messages.values())
            self.log("triage: " + (hyps[0].cause if hyps else "no hypothesis"))

            # 1. known breaking changes
            cms = [cm for cm, _ in codemods.relevant(upgrades, blob) if cm.id not in tried_codemods]
            if cms:
                tried_codemods |= {cm.id for cm in cms}
                changed = codemods.apply_to_repo(self.repo, cms)
                if changed:
                    st.codemods += list(changed)
                    res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] codemod",
                                                "; ".join(f"{k}: {', '.join(v)}" for k, v in changed.items())))
                    audit.write("fix", strategy="codemod", set=tag, changed=changed)
                    continue

            top = next((h for h in hyps if h.package in upgrades), None)
            # 2. adaptations a human accepted before
            if self.use_kb and top and top.package not in tried_kb:
                tried_kb.add(top.package)
                old, new = upgrades[top.package]
                files = None
                for entry in kb.recall(top.package, old, new):
                    try:
                        files = apply_edits(self.repo, [Edit(**e) for e in entry["edits"]], None)
                    except (EditError, TypeError):
                        continue
                    res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] kb",
                                                f"reused accepted edits for {top.package} in {', '.join(files)}"))
                    audit.write("fix", strategy="kb", set=tag, files=files)
                    break
                if files:
                    continue

            # 3. co-upgrade a pinned library that broke with the new version
            co = self._coupgrade(after, hyps, co_ladders, st)
            if co:
                res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] co-upgrade", co))
                audit.write("fix", strategy="co-upgrade", set=tag, detail=co)
                active = self._resolve(active, res, audit, tag, st.coupgrades, failed)
                continue

            # 3b. the failure is inside the upgraded package itself: the smallest
            #     fixed release may be broken here; climb to a later clean one
            inside = next((h for h in hyps if h.inside and h.package in {norm_py(f.dep.name) for f in active}), None)
            if inside:
                climbed = self._climb(inside.package, active, climb_ladders)
                if climbed:
                    res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] climb", climbed))
                    audit.write("fix", strategy="climb", set=tag, detail=climbed)
                    active = self._resolve(active, res, audit, tag, st.coupgrades, failed)
                    continue

            # 4. guarded model edit, only on files the failure names
            if self.model and llm_used < self.max_llm and self.model_calls < self.max_model_calls and after.env_ok:
                llm_used += 1
                self.model_calls += 1
                if self._llm_attempt(after, hyps, upgrades, res, audit, tag, st):
                    continue

            # 5. nothing left to try for this set: record who the evidence blames
            if top:
                st.culprits.append(top.package)
                failed.setdefault(top.package, "breaks the project and no verified adaptation was found: " + top.cause)
            st.reason = hyps[0].cause if hyps else (after.note or "tests fail")
            break
        else:
            st.reason = st.reason or f"still failing after {budget} attempts"
        return st

    def _coupgrade(self, after: TestRun, hyps, ladders: dict, st: SetResult) -> str | None:
        """A pinned library (not upgraded) hit the break: move it to a release
        that works with the new version. Tried least-disruptive first."""
        if not after.env_ok:   # nothing installed: resolver problems are _resolve's job
            return None
        via = next((h.via for h in hyps if h.via and h.via in self.pinned), None)
        if not via:
            return None
        if via not in ladders:
            ladders[via] = coupgrade.ladder(self.pinned[via])
        if not ladders[via]:
            return None
        new = ladders[via].pop(0)
        dep = self.pinned[via]
        h = next(h for h in hyps if h.via == via)
        try:
            bump(self.repo, dep, new)
        except BumpError:
            return None
        current = next((c["to"] for c in st.coupgrades if norm_py(c["package"]) == via), dep.version)
        why = (f"{via} {current} breaks with the new {h.package}" if h.package
               else f"{via} {current} is incompatible here ({h.cause.split(': ', 1)[-1].split(' (')[0][:80]})")
        st.coupgrades[:] = [c for c in st.coupgrades if norm_py(c["package"]) != via]
        st.coupgrades.append({"package": dep.name, "from": dep.version, "to": new, "why": why})
        return f"{dep.name} {current} -> {new} ({why})"

    def _climb(self, name: str, active: list[Finding], ladders: dict) -> str | None:
        """Move a target to a later clean release (newest patch of its minor,
        then newest of its major, then newest overall). The new version must
        still clear every advisory, so the security fix is never weakened."""
        f = next(x for x in active if norm_py(x.dep.name) == name)
        if name not in ladders:
            at = Dependency(f.dep.name, f.target_version, f.dep.ecosystem, f.dep.manifest)
            ladders[name] = coupgrade.ladder(at)
        if not ladders[name]:
            return None
        new = ladders[name].pop(0)
        old = f.target_version
        try:
            bump(self.repo, f.dep, new)
        except BumpError:
            return None
        f.target_version = new
        f.upgrade_kind = versions.upgrade_kind(f.dep.version, new, f.dep.ecosystem)
        f.target_reason += f"; raised from {old} because {old} fails inside the package on this platform"
        return f"{f.dep.name} target {old} -> {new} (the error is raised inside {f.dep.name} {old})"

    def _llm_attempt(self, after, hyps, upgrades, res, audit, tag, st: SetResult) -> bool:
        files = [h.location.rsplit(":", 1)[0] for h in hyps if h.location]
        blob = "\n".join(after.messages.values()) or after.output_tail
        root = str(self.repo).replace("\\", "/") + "/"
        for path in re.findall(r"([\w./\\:-]+\.py)", blob):
            p = path.replace("\\", "/")
            for cand in (p, p.split(root)[-1]):
                if not cand.startswith("/") and ":" not in cand and (self.repo / cand).is_file():
                    files.append(cand)
        # The traceback may show only the test (a caught exception turns into a
        # wrong value). Also offer project files that import an upgraded package.
        mods = {norm_py(k).replace("-", "_") for k in upgrades} | {m for k in upgrades for m in _import_names(k)}
        alt = "|".join(map(re.escape, sorted(mods)))
        imp = re.compile(rf"^\s*(?:from\s+(?:{alt})(?:\.|\s)|import\s+(?:{alt})\b)", re.M) if mods else None
        if imp:
            for p in sorted(self.repo.rglob("*.py")):
                rel = p.relative_to(self.repo).as_posix()
                if rel in files or not editable(rel) or set(p.relative_to(self.repo).parts) & {".venv", "venv", "site-packages"}:
                    continue
                try:
                    if imp.search(p.read_text(encoding="utf-8", errors="replace")):
                        files.append(rel)
                except OSError:
                    continue
        # source before tests: the fix belongs in the code under test
        files = sorted(dict.fromkeys(f for f in files if editable(f)),
                       key=lambda f: (bool(re.search(r"(^|/)tests?/|test_", f)), files.index(f)))[:6]

        def note(text: str) -> None:
            res.attempts.append(Attempt(len(res.attempts) + 1, f"[{tag}] llm", text))

        if not files:
            note("skipped: failure names no editable project file")
            return False
        contents = {f: (self.repo / f).read_bytes().decode("utf-8", errors="replace") for f in files}
        problem = "Security upgrades applied: " + ", ".join(f"{k} {a} -> {b}" for k, (a, b) in upgrades.items())
        hyp_txt = "\n".join(f"- ({h.confidence:.0%}) {h.cause}\n  evidence: " + " | ".join(h.evidence) for h in hyps[:3])
        try:
            edits, why, flags = llm.propose_edits(self.model, problem=problem, failure=blob[-8000:],
                                                  files=contents, hypotheses=hyp_txt)
        except (llm.ModelUnavailable, ValueError) as exc:
            note(f"model step failed: {exc}")
            audit.write("fix", strategy="llm", set=tag, error=str(exc))
            return False
        if flags:
            res.caveats.append(f"possible prompt-injection text in repo/log content: {flags}")
        if not edits:
            note(f"model declined: {why[:200]}")
            return False
        try:
            changed = apply_edits(self.repo, [Edit(e["path"], e["old"], e["new"]) for e in edits], set(files))
        except EditError as exc:
            note(f"edit rejected: {exc}")
            audit.write("fix", strategy="llm", set=tag, rejected=str(exc))
            # A quoting mistake (anchor not found / ambiguous) is worth one
            # corrected retry; a scope violation (manifest, CI, other file) is not.
            if not re.search(r"not found|matches \d+ places", str(exc)) or self.model_calls >= self.max_model_calls:
                return False
            self.model_calls += 1
            try:
                edits, why, _ = llm.propose_edits(self.model, problem=problem, failure=blob[-8000:], files=contents,
                                                  hypotheses=hyp_txt, feedback=str(exc))
                changed = apply_edits(self.repo, [Edit(e["path"], e["old"], e["new"]) for e in edits], set(files))
            except (llm.ModelUnavailable, ValueError, EditError) as exc2:
                note(f"corrected retry also failed: {exc2}")
                audit.write("fix", strategy="llm", set=tag, rejected_retry=str(exc2))
                return False
            if not edits:
                return False
            note("corrected retry applied after the quoted text did not match")
        st.llm_edits += edits
        note(f"{len(edits)} edit(s) in {', '.join(changed)}: {why[:200]}")
        audit.write("fix", strategy="llm", set=tag, files=changed, explanation=why, edits=edits)
        return True

    # -------------------------------------------------------------- gates
    def _gates(self, res: RunResult, baseline: TestRun, after: TestRun, before_installed) -> list[Gate]:
        g: list[Gate] = []
        if not res.fixed:
            g.append(Gate("A fix was verified", False, "every upgrade was set aside or failed"))
            return g
        ok, broken = tests_hold(baseline, after)
        g.append(Gate("Environment installs with new versions", after.ran, after.note or "installed and ran"))
        if baseline.ran:
            g.append(Gate("Previously passing tests still pass", ok,
                          f"{len(baseline.passed)} passed before, all still pass" if ok
                          else f"{len(broken)} broke: {', '.join(broken[:5])}"))
            g.append(Gate("No tests lost", after.total >= baseline.total,
                          f"{baseline.total} before, {after.total} after"))
            pre = baseline.failed | baseline.errors
            if pre:
                res.caveats.append(f"{len(pre)} test(s) already failed before the change (not caused by it)")
        else:
            g.append(Gate("Tests pass after the change", ok,
                          f"{len(after.passed)} passed, {len(after.failed | after.errors)} failed"))
            res.caveats.append(f"baseline tests could not run ({baseline.note}); no before/after comparison")
        if after.ran and 0 < after.total < 10:
            res.caveats.append(f"only {after.total} test(s) exist: passing them is weak evidence that behaviour is unchanged")
        if after.ran and after.total == 0:
            g.append(Gate("Tests exercise the code", False, "no tests collected: only installation was verified",
                          blocking=False))

        eco = res.fixed[0].dep.ecosystem
        try:
            if res.coupgrades:
                co_adv = osv.advisories([Dependency(c["package"], c["to"], eco, "co-upgrade") for c in res.coupgrades])
                g.append(Gate("Co-upgrades carry no advisories", not co_adv,
                              ", ".join(f"{c['package']} {c['from']}->{c['to']}" for c in res.coupgrades) if not co_adv
                              else f"affected: {[d.name for d in co_adv]}"))
                res.caveats.append("co-upgraded to keep the project working: "
                                   + "; ".join(f"{c['package']} {c['from']}->{c['to']} ({c['why']})" for c in res.coupgrades))
            # Rescan what is ACTUALLY there, not what we meant to install: the
            # manifest as it now reads, and (Python) the environment the tests ran in.
            declared = {norm_py(d.name): d.version for d in discover(self.repo) if d.pinned}
            after_installed = self.runner.installed(self.last_label)
            installed = {norm_py(n): v for n, v in (after_installed or [])}
            actual, mismatch = [], []
            for f in res.fixed:
                k = norm_py(f.dep.name)
                v = installed.get(k) or declared.get(k) or f.target_version
                if declared.get(k) and declared[k] != f.target_version:
                    mismatch.append(f"{f.dep.name}: manifest says {declared[k]}, fix intended {f.target_version}")
                actual.append(Dependency(f.dep.name, v, eco, f.dep.manifest))
            # Advisories with no fixed release anywhere cannot be cleared by any
            # upgrade: they are reported to the person, not counted as a failed fix.
            residual_ids = {i for f in res.fixed for a in f.advisories if not a.fixed_in for i in (a.id, *a.aliases)}
            left, residual = {}, []
            for d, advs in osv.advisories(actual).items():
                for a in advs:
                    if {a.id, *a.aliases} & residual_ids:
                        residual.append(f"{d.name} {a.id}")
                    else:
                        left.setdefault(d.name, []).append(a.id)
            if residual:
                res.caveats.append("advisories with no fix available anywhere remain (decide whether to accept the "
                                   "risk or replace the package): " + ", ".join(sorted(set(residual))))
            detail = ("all {} advisories cleared at the versions actually installed".format(
                sum(len(f.advisories) for f in res.fixed)) if not left else f"still affected: {left}")
            g.append(Gate("Targeted advisories resolved (rescan)", not left and not mismatch,
                          detail if not mismatch else "; ".join(mismatch)))
            res.advisories_before = {f.dep.name: [a.id for a in f.advisories] for f in res.fixed}
            if before_installed is not None and after_installed is not None:
                b = _adv_ids(before_installed, eco)
                a = _adv_ids(after_installed, eco)
                new = {k: sorted(v - b.get(k, set())) for k, v in a.items() if v - b.get(k, set())}
                g.append(Gate("No new advisories in installed set (rescan)", not new,
                              f"{sum(len(v) for v in b.values())} advisories before, "
                              f"{sum(len(v) for v in a.values())} after across all installed packages"
                              if not new else f"introduced: {new}"))
                res.advisories_after = {k: sorted(v) for k, v in a.items()}
            else:
                known = {norm_py(f.dep.name) for f in res.findings}
                newly = [f"{d.name}@{d.version}" for d in osv.advisories(discover(self.repo)) if norm_py(d.name) not in known]
                g.append(Gate("No new advisories in manifests (rescan)", not newly, "none" if not newly else ", ".join(newly)))
        except osv.OsvError as exc:
            g.append(Gate("Targeted advisories resolved (rescan)", False, f"rescan could not run: {exc}"))

        allowed = {p for p in gitutil.changed_files(self.repo, self.base_rev)
                   if re.search(r"(requirements[^/]*\.txt|pyproject\.toml|package\.json|go\.(mod|sum))$", p)}
        g += risk.check(res.diff, allowed)
        majors = [f"{f.dep.name} {f.dep.version}->{f.target_version}" for f in res.fixed if f.upgrade_kind == "major"]
        if majors:
            res.caveats.append("major-version upgrade(s), read the changelog: " + ", ".join(majors))
        if res.llm_edits:
            res.caveats.append(f"{len(res.llm_edits)} code edit(s) written by a model; review them line by line")
        if res.escalated:
            res.caveats.append(f"{len(res.escalated)} finding(s) not fixed here, see Escalated")
        return g

    def _finish(self, res: RunResult, audit: AuditLog, t0: float) -> RunResult:
        res.duration_s = time.monotonic() - t0
        (self.workdir / "REPORT.md").write_text(report.markdown(res), encoding="utf-8")
        gitutil.write_patch(self.workdir / "fix.patch", res.diff)
        evidence = report.evidence_json(res)
        (self.workdir / "evidence.json").write_text(json.dumps(evidence, indent=1, default=str), encoding="utf-8")
        digest = hashlib.sha256((res.diff + json.dumps(evidence, sort_keys=True, default=str)).encode()).hexdigest()
        audit.write("verdict", verdict=res.verdict.value, reasons=res.reasons, evidence_sha256=digest,
                    fixed=[f.dep.name for f in res.fixed], escalated=[f.dep.name for f, _ in res.escalated])
        self.log(f"verdict: {res.verdict.value} - report at {self.workdir / 'REPORT.md'}")
        return res


_IMPORT_NAMES = {"pyjwt": ["jwt"], "pillow": ["PIL"], "pyyaml": ["yaml"], "beautifulsoup4": ["bs4"],
                 "scikit-learn": ["sklearn"], "python-dateutil": ["dateutil"], "pycryptodome": ["Crypto"],
                 "python-dotenv": ["dotenv"], "attrs": ["attr", "attrs"], "markdown": ["markdown"]}


def _import_names(dist: str) -> list[str]:
    return _IMPORT_NAMES.get(norm_py(dist), [])


def _adv_ids(pkgs: list[tuple[str, str]], eco: Ecosystem) -> dict[str, set[str]]:
    deps = [Dependency(n, v, eco, "<installed>", False, True) for n, v in pkgs]
    out: dict[str, set[str]] = {}
    for d, advs in osv.advisories(deps).items():
        out[norm_py(d.name)] = {min([a.id, *a.aliases]) for a in advs}   # alias-stable key
    return out


def _finding_json(f: Finding) -> dict:
    return {"package": f.dep.name, "version": f.dep.version, "manifest": f.dep.manifest,
            "target": f.target_version, "kind": f.upgrade_kind, "reason": f.target_reason,
            "severity": f.max_severity, "advisories": [a.id for a in f.advisories]}
