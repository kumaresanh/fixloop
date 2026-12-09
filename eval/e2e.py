"""End-to-end runs of the whole loop on real and seeded projects, with the
outcome each one should reach. No model is used (the guarded-edit path is
covered by tests/test_integration.py with a replayed reply).

usage: python eval/e2e.py [case ...]
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fixloop.pipeline import Pipeline   # noqa: E402

C = ROOT / "eval" / "cases"
# case: (only, what a correct outcome is)
CASES = {
    "microblog-v0.15": (None, "real app; all fixable advisories fixed, tests hold, rescan clean"),
    "seeded-werkzeug-urls": (["werkzeug"], "Werkzeug 3 break in project code repaired by codemod, verified"),
    "seeded-flask22-coupgrade": (["werkzeug"], "Werkzeug 3 break inside Flask 2.2 repaired by co-upgrading Flask"),
    "flasky": (None, "2017 pins, red baseline: no unverified change; report names how far it got and the blocker"),
}


def expect(name: str, res) -> tuple[bool, str]:
    v = res.verdict.value
    if name == "microblog-v0.15":
        ok = v in ("ready_for_review", "needs_attention") and not res.escalated and len(res.fixed) == len(res.findings)
    elif name in ("seeded-werkzeug-urls", "seeded-flask22-coupgrade"):
        ok = v == "needs_attention" and [f.dep.name for f in res.fixed] == ["Werkzeug"]
        if name.endswith("coupgrade"):
            ok = ok and any(c["package"].lower() == "flask" for c in res.coupgrades)
        else:
            ok = ok and bool(res.codemods_applied)
    else:  # flasky: must not claim a fix it cannot prove
        ok = v in ("baseline_red", "escalated") and not res.fixed and not res.diff
    return ok, v


def main(names: list[str]) -> int:
    rows = []
    for name in names or list(CASES):
        only, goal = CASES[name]
        work = Path(tempfile.mkdtemp(prefix=f"fl-e2e-{name}-"))
        res = Pipeline(C / name, workroot=work, model=None, only=only, log=lambda *a: None).run()
        ok, v = expect(name, res)
        row = {"case": name, "goal": goal, "ok": ok, "verdict": v, "fixed": [f"{f.dep.name} {f.dep.version}->{f.target_version}" for f in res.fixed],
               "coupgrades": [f"{c['package']} {c['from']}->{c['to']}" for c in res.coupgrades],
               "codemods": res.codemods_applied, "escalated": len(res.escalated),
               "advisories_cleared": sum(len(f.advisories) for f in res.fixed),
               "tests": {"before": len(res.baseline.passed) if res.baseline else None,
                         "after": len(res.after.passed) if res.after else None},
               "cycles": len(res.attempts), "seconds": round(res.duration_s), "report": str(work / "REPORT.md")}
        rows.append(row)
        print(f"{'OK  ' if ok else 'MISS'} {name:26} {v:17} fixed={len(res.fixed):2} advisories={row['advisories_cleared']:3} "
              f"co-upgrades={len(res.coupgrades)} escalated={len(res.escalated)} {row['seconds']}s")
    (ROOT / "eval" / "results").mkdir(exist_ok=True)
    (ROOT / "eval" / "results" / "e2e.json").write_text(json.dumps(rows, indent=1))
    print(f"\ne2e: {sum(r['ok'] for r in rows)}/{len(rows)} reached the correct outcome")
    return 0 if all(r["ok"] for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
