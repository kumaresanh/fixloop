"""fixloop command line.

  fixloop scan   <repo>                 FIND only: vulnerable deps and the version that fixes them
  fixloop run    <repo> [--only pkg]    FIND -> FIX -> VERIFY, writes the evidence bundle
  fixloop triage <repo> [--log FILE]    root-cause a failing test run or CI log
  fixloop decide <run-dir> accept|reject --by NAME [--reason TEXT]
  fixloop audit  <run-dir>              verify the run's hash-chained audit log
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from . import gitutil, kb, llm
from .audit import AuditLog


def _scan(a) -> int:
    from .scan import scan
    findings, unpinned = scan(Path(a.repo))
    if a.json:
        print(json.dumps([{"package": f.dep.name, "version": f.dep.version, "manifest": f.dep.manifest,
                           "target": f.target_version, "kind": f.upgrade_kind, "severity": f.max_severity,
                           "advisories": [x.id for x in f.advisories], "reason": f.target_reason}
                          for f in findings], indent=1))
        return 1 if findings else 0
    for f in findings:
        print(f"{f.max_severity:8} {f.dep.name} {f.dep.version} -> {f.target_version or 'NO FIX'} "
              f"[{f.upgrade_kind or '-'}] {len(f.advisories)} advisories  ({f.dep.manifest})")
        print(f"         {f.target_reason}")
    if unpinned:
        print(f"\n{len(unpinned)} declaration(s) without an exact version were not scanned: "
              + ", ".join(d.name for d in unpinned[:15]))
    print(f"\n{len(findings)} vulnerable package(s)")
    return 1 if findings else 0


def _run(a) -> int:
    from .pipeline import Pipeline
    model = None if a.no_llm else llm.default_model()
    if not a.no_llm and model is None:
        print("note: no model credentials; guarded LLM edits and review are skipped", file=sys.stderr)
    spec = None
    if a.python or a.requirements or a.test_args:
        # options from the desktop app (or the command line) override .fixloop.toml
        from .runner import RepoSpec
        spec = RepoSpec.load(Path(a.repo))
        if a.python:
            spec.python = a.python
        if a.requirements:
            spec.requirements = [x.strip() for x in a.requirements.split(",") if x.strip()]
        if a.test_args:
            spec.test_args = a.test_args.split()
    only = [o.strip() for x in (a.only or []) for o in x.split(",") if o.strip()] or None
    res = Pipeline(Path(a.repo), workroot=Path(a.workdir) if a.workdir else None, model=model,
                   reviewer=None if a.no_llm else llm.review_model(), spec=spec,
                   only=only, use_kb=not a.no_kb).run()
    print(f"\n{res.verdict.value}: fixed {len(res.fixed)}, escalated {len(res.escalated)}")
    for r in res.reasons:
        print(f"  - {r}")
    print(f"evidence: {res.workdir}")
    return 0 if res.verdict.value in ("ready_for_review", "needs_attention", "nothing_to_do") else 2


def _triage(a) -> int:
    from .models import TestRun
    from .runner import RepoSpec, Runner
    from .triage import triage
    repo = Path(a.repo).resolve()
    if a.log:
        text = Path(a.log).read_text(encoding="utf-8", errors="replace")
        run = TestRun(ok=False, ran=True, failed={"log"}, messages={"log": text}, output_tail=text[-6000:])
    else:
        work = Path(a.workdir or (Path.home() / ".fixloop" / "triage"))
        work.mkdir(parents=True, exist_ok=True)
        run = Runner(RepoSpec.load(repo), work).run(repo, "triage")
    upgrades = {}
    for u in a.upgrade or []:
        name, _, rng = u.partition("=")
        old, _, new = rng.partition("..")
        upgrades[name] = (old, new)
    changed = gitutil.changed_files(repo, a.since) if a.since and gitutil.is_repo(repo) else []
    from .manifests import discover
    pinned = {d.name for d in discover(repo) if d.pinned}   # lets library frames be attributed
    hyps = triage(run, repo, upgrades, changed, None, pinned)
    if not hyps:
        print("no failing tests" if run.ran else f"tests did not run: {run.note}")
        return 0
    for h in hyps:
        print(f"[{h.confidence:.0%}] {h.cause}" + (f"  @ {h.location}" if h.location else ""))
        for e in h.evidence:
            print(f"      - {e}")
        if h.suggested_fix:
            print(f"      fix: {h.suggested_fix}")
    return 1


def _decide(a) -> int:
    run = Path(a.run_dir)
    audit = AuditLog(run / "audit.jsonl")
    ok, why = audit.verify()
    if not ok:
        print(f"refusing: audit log is not intact ({why})", file=sys.stderr)
        return 3
    entries = audit.entries()
    v = next((e for e in reversed(entries) if e["stage"] == "verdict"), None)
    if v is None:
        print("refusing: run has no verdict", file=sys.stderr)
        return 3
    if any(e["stage"] == "decision" for e in entries):
        print("refusing: this run was already decided", file=sys.stderr)
        return 3
    diff = (run / "fix.patch").read_bytes().decode("utf-8")
    evidence = json.loads((run / "evidence.json").read_text(encoding="utf-8"))
    digest = hashlib.sha256((diff + json.dumps(evidence, sort_keys=True, default=str)).encode()).hexdigest()
    if digest != v["data"]["evidence_sha256"]:
        print("refusing: the patch or evidence changed after the verdict was recorded", file=sys.stderr)
        return 3
    if a.decision == "accept" and v["data"]["verdict"] == "blocked" and not a.override:
        print("refusing: verdict is BLOCKED. Pass --override with a --reason to accept anyway.", file=sys.stderr)
        return 3
    if a.decision == "accept" and not diff.strip():
        print("refusing: there is no change to accept", file=sys.stderr)
        return 3

    branch = None
    if a.decision == "accept":
        src = Path(evidence["repo"])
        if gitutil.is_repo(src):
            branch = f"fixloop/{evidence['run_id']}"
            wt = run / "accepted"
            gitutil.git(src, "worktree", "add", "-q", "-b", branch, str(wt), "HEAD")
            gitutil.write_patch(run / "accepted.patch", diff)
            gitutil.git(wt, "apply", "--whitespace=nowarn", str((run / "accepted.patch").resolve()))
            gitutil.git(wt, "add", "-A")
            title = "Security fix: " + ", ".join(f"{f['package']} {f['from']}->{f['to']}" for f in evidence["fixed"])
            gitutil.git(wt, "commit", "-q", "--no-verify", "-m", title + "\n\n" +
                        f"Verified by fixloop run {evidence['run_id']}; accepted by {a.by}.\n"
                        + (f"Reason: {a.reason}\n" if a.reason else ""))
            print(f"branch {branch} created in {src} (worktree {wt}); your checkout was not touched.")
            print(f"PR body: {run / 'REPORT.md'}")
            print(f"to publish:  git -C \"{src}\" push -u origin {branch}")
        else:
            print(f"source is not a git repository; apply {run / 'fix.patch'} by hand")
    # Model-written adaptations become reusable only through a human decision.
    if evidence.get("llm_edits"):
        cause = "; ".join(h["cause"] for h in evidence.get("hypotheses", [])[:1])
        for f in evidence["fixed"]:
            kb.record(f["package"], f["from"], f["to"], evidence["llm_edits"], a.decision == "accept",
                      evidence["run_id"], cause)
    audit.write("decision", decision=a.decision, by=a.by, reason=a.reason, branch=branch,
                override=bool(a.override), verdict=v["data"]["verdict"])
    print(f"recorded: {a.decision} by {a.by}")
    return 0


def _audit(a) -> int:
    ok, why = AuditLog(Path(a.run_dir) / "audit.jsonl").verify()
    print(("intact: " if ok else "TAMPERED: ") + why)
    return 0 if ok else 3


def main(argv: list[str] | None = None) -> int:
    # A Windows console may be cp1252: never crash on a character it lacks.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    p = argparse.ArgumentParser(prog="fixloop", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("repo"); s.add_argument("--json", action="store_true"); s.set_defaults(fn=_scan)
    r = sub.add_parser("run"); r.add_argument("repo"); r.add_argument("--only", action="append")
    r.add_argument("--workdir"); r.add_argument("--no-llm", action="store_true"); r.add_argument("--no-kb", action="store_true")
    r.add_argument("--python", help="interpreter for the test environment, e.g. 3.11")
    r.add_argument("--requirements", help="comma-separated requirement files to install")
    r.add_argument("--test-args", help="extra pytest arguments")
    r.set_defaults(fn=_run)
    t = sub.add_parser("triage"); t.add_argument("repo"); t.add_argument("--log"); t.add_argument("--since")
    t.add_argument("--upgrade", action="append", help="pkg=OLD..NEW, a version change to consider")
    t.add_argument("--workdir"); t.set_defaults(fn=_triage)
    d = sub.add_parser("decide"); d.add_argument("run_dir"); d.add_argument("decision", choices=["accept", "reject"])
    d.add_argument("--by", required=True); d.add_argument("--reason", default="")
    d.add_argument("--override", action="store_true"); d.set_defaults(fn=_decide)
    au = sub.add_parser("audit"); au.add_argument("run_dir"); au.set_defaults(fn=_audit)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
