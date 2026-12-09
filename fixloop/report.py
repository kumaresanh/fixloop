"""The evidence bundle a person reads before deciding. It doubles as the PR
body. Facts first, verdict and the reasons for it at the top, nothing the
pipeline did not check presented as checked."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .pipeline import RunResult

ICON = {"ready_for_review": "READY FOR REVIEW", "needs_attention": "NEEDS ATTENTION", "blocked": "BLOCKED",
        "escalated": "ESCALATED TO A PERSON", "nothing_to_do": "NOTHING TO DO", "baseline_red": "BASELINE FAILING"}


def markdown(r: "RunResult") -> str:
    L: list[str] = []
    L.append(f"# fixloop: {ICON.get(r.verdict.value, r.verdict.value)}")
    L.append("")
    L.append(f"Run `{r.run_id}` on `{r.repo}` · {r.duration_s:.0f}s")
    L.append("")
    if r.reasons:
        L.append("**Why this verdict**")
        L += [f"- {x}" for x in r.reasons]
        L.append("")
    if r.fixed:
        L.append("## Fixed and verified")
        L.append("| Package | From | To | Change | Severity | Advisories |")
        L.append("|---|---|---|---|---|---|")
        for f in r.fixed:
            ids = ", ".join(sorted({c for a in f.advisories for c in (a.cves or [a.id])}))
            L.append(f"| {f.dep.name} | {f.dep.version} | {f.target_version} | {f.upgrade_kind} | {f.max_severity} | {ids} |")
        L.append("")
        L += [f"- **{f.dep.name}**: {f.target_reason}" for f in r.fixed]
        L.append("")
    if r.coupgrades:
        L.append("## Co-upgraded (needed for the fix to work)")
        L += [f"- **{c['package']}** {c['from']} -> {c['to']}: {c['why']}" for c in r.coupgrades]
        L.append("")
    if r.gates:
        L.append("## Gates")
        L.append("| Check | Result | Detail |")
        L.append("|---|---|---|")
        for g in r.gates:
            res = "pass" if g.passed else ("FAIL" if g.blocking else "caveat")
            L.append(f"| {g.name} | {res} | {g.detail.replace('|', '/')} |")
        L.append("")
    if r.caveats:
        L.append("## Caveats")
        L += [f"- {c}" for c in r.caveats]
        L.append("")
    if r.baseline or r.after:
        L.append("## Tests before and after")
        L.append("| | ran | passed | failed | errors | skipped |")
        L.append("|---|---|---|---|---|---|")
        for name, t in (("before", r.baseline), ("after", r.after)):
            if t:
                L.append(f"| {name} | {t.ran} | {len(t.passed)} | {len(t.failed)} | {len(t.errors)} | {len(t.skipped)} |")
        L.append("")
    if r.attempts:
        L.append("## What was tried")
        for a in r.attempts:
            t = a.tests
            res = "" if not t else (f" → tests: {t['passed']} passed, {t['failed']} failed, {t['errors']} errors"
                                    if t["ran"] else f" → did not run ({t['note']})")
            L.append(f"{a.n}. **{a.strategy}** — {a.detail}{res}")
        L.append("")
    if r.hypotheses:
        L.append("## Root-cause analysis" + (" (of the failures met on the way)" if r.fixed else ""))
        for h in r.hypotheses[:4]:
            L.append(f"- **{h.confidence:.0%}** {h.cause}" + (f" — at `{h.location}`" if h.location else ""))
            L += [f"  - {e}" for e in h.evidence]
            if h.suggested_fix:
                L.append(f"  - suggested: {h.suggested_fix}")
        L.append("")
    if r.progress and not r.fixed:
        L.append("## How far the full upgrade got")
        L.append(f"{r.progress['cycles']} step(s); repaired automatically on the way:")
        L += [f"- {x}" for x in r.progress["repaired"]] or ["- nothing"]
        b = r.progress.get("blocker")
        if b:
            L.append("")
            L.append(f"**Stopped at:** {b['cause']}" + (f" — at `{b['location']}`" if b.get("location") else ""))
            L += [f"  - {e}" for e in b.get("evidence", [])[:5]]
            L.append("  - this needs a code change: run with model credentials for a guarded, verified edit, "
                     "or make it by hand and re-run")
        L.append("")
    if r.escalated:
        L.append("## Escalated (needs a person)")
        for f, why in r.escalated:
            L.append(f"- **{f.dep.name} {f.dep.version}** ({f.max_severity}; "
                     f"{', '.join(a.id for a in f.advisories[:4])}): {why}")
        L.append("")
    if r.unpinned:
        L.append("## Not scanned (no exact version)")
        L.append("These declarations give a range, so the installed version is unknown. Add a lockfile to scan them.")
        L += [f"- `{d.manifest}`: {d.name} {d.spec}" for d in r.unpinned[:30]]
        L.append("")
    if r.review:
        L.append("## Adversarial review")
        L.append(f"Recommendation: **{r.review['recommendation']}** (risk {r.review.get('risk')})")
        L += [f"- {c}" for c in r.review.get("concerns", [])]
        L.append("")
    if r.diff:
        L.append("## Diff")
        L.append("```diff")
        L.append(r.diff[:30000] + ("\n... (truncated, see fix.patch)" if len(r.diff) > 30000 else ""))
        L.append("```")
        L.append("")
    L.append("---")
    L.append("Decide with `fixloop decide <run-dir> accept|reject --by <name> --reason \"...\"`. "
             "Nothing is merged or pushed until a person accepts.")
    return "\n".join(L)


def evidence_json(r: "RunResult") -> dict:
    return {
        "run_id": r.run_id, "repo": str(r.repo), "verdict": r.verdict.value, "reasons": r.reasons,
        "fixed": [{"package": f.dep.name, "from": f.dep.version, "to": f.target_version, "kind": f.upgrade_kind,
                   "manifest": f.dep.manifest, "advisories": [a.id for a in f.advisories]} for f in r.fixed],
        "escalated": [{"package": f.dep.name, "version": f.dep.version, "reason": why,
                       "advisories": [a.id for a in f.advisories]} for f, why in r.escalated],
        "gates": [g.to_json() for g in r.gates], "caveats": r.caveats,
        "baseline": r.baseline.to_json() if r.baseline else None,
        "after": r.after.to_json() if r.after else None,
        "attempts": [a.__dict__ for a in r.attempts],
        "hypotheses": [h.__dict__ for h in r.hypotheses],
        "codemods": r.codemods_applied, "coupgrades": r.coupgrades, "llm_edits": r.llm_edits, "review": r.review,
        "advisories_before": r.advisories_before, "advisories_after": r.advisories_after,
        "progress": r.progress, "duration_s": round(r.duration_s, 1),
    }
