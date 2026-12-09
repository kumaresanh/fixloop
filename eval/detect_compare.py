"""Detection accuracy: fixloop's scanner vs pip-audit (PyPA's reference tool)
on real pinned requirement files.

Both tools get exactly the same input: the exactly-pinned lines of each file.
Advisories are matched alias-aware (a GHSA and its PYSEC twin are one finding).
Every disagreement is printed so it can be adjudicated against the OSV record.

usage: python eval/detect_compare.py eval/corpus/*.txt
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fixloop import osv, versions                 # noqa: E402
from fixloop.manifests import norm_py, parse_requirements   # noqa: E402
from fixloop.models import Ecosystem              # noqa: E402
from fixloop.scan import scan                     # noqa: E402

PIP_AUDIT = ROOT / ".venv" / "Scripts" / "pip-audit.exe"


def pinned_lines(path: Path) -> list[str]:
    seen = {}
    for d in parse_requirements(path, path.name):
        if d.pinned:
            seen[norm_py(d.name)] = f"{d.name}=={d.version}"
    return sorted(seen.values())


def run_pip_audit(req: Path) -> dict[str, list[dict]]:
    p = subprocess.run([str(PIP_AUDIT), "-r", str(req), "--no-deps", "--disable-pip", "-f", "json",
                        "--progress-spinner", "off", "-s", "osv"], capture_output=True, text=True, timeout=900)
    try:
        data = json.loads(p.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"pip-audit failed: {p.stderr[-800:]}")
    out = {}
    for dep in data.get("dependencies", []):
        if dep.get("vulns"):
            out[norm_py(dep["name"])] = dep["vulns"]
    return out


def keyset(vid: str, aliases) -> frozenset:
    return frozenset([vid, *(aliases or [])])


def compare(path: Path) -> dict:
    lines = pinned_lines(path)
    with tempfile.TemporaryDirectory() as td:
        req = Path(td) / "requirements.txt"
        req.write_text("\n".join(lines) + "\n")
        ref = run_pip_audit(req)
        findings, _ = scan(Path(td))
    ours = {norm_py(f.dep.name): f for f in findings}
    r = {"file": path.name, "pinned": len(lines), "ref_pkgs": len(ref), "our_pkgs": len(ours),
         "pkg_tp": 0, "pkg_fp": [], "pkg_fn": [], "adv_tp": 0, "adv_fp": [], "adv_fn": [],
         "fix_ok": 0, "fix_low": [], "fix_high": [], "fix_none": []}
    for name in sorted(set(ref) | set(ours)):
        if name in ref and name in ours:
            r["pkg_tp"] += 1
        elif name in ours:
            r["pkg_fp"].append(f"{name}=={ours[name].dep.version} {[a.id for a in ours[name].advisories]}")
            continue
        else:
            r["pkg_fn"].append(f"{name} {[v['id'] for v in ref[name]]}")
            continue
        f = ours[name]
        refsets = {keyset(v["id"], v.get("aliases")) for v in ref[name]}
        oursets = [keyset(a.id, a.aliases) for a in f.advisories]
        for rs in refsets:
            if any(rs & o for o in oursets):
                r["adv_tp"] += 1
            else:
                r["adv_fn"].append(f"{name}: {sorted(rs)[0]}")
        for o in oursets:
            if not any(o & rs for rs in refsets):
                r["adv_fp"].append(f"{name}: {sorted(o)[0]}")
        # Is our chosen version still affected by any advisory the reference reports?
        # Judged by OSV itself (pip-audit's fix list sometimes names only the newest
        # branch's fix, which would wrongly make a correct backport look "too low").
        if not f.target_version:
            r["fix_none"].append(f"{name}: {f.target_reason[:140]}")
            continue
        still = set(osv.query_ids([(f.dep.name, f.target_version, Ecosystem.PYPI)])[0])
        hit = [sorted(rs)[0] for rs in refsets if rs & still]
        if hit:
            r["fix_low"].append(f"{name}: ours {f.target_version} still affected by {hit}")
        else:
            r["fix_ok"] += 1
    return r


def main(paths: list[str]) -> None:
    tot = {k: 0 for k in ("pkg_tp", "pkg_fp", "pkg_fn", "adv_tp", "adv_fp", "adv_fn", "fix_ok", "fix_low", "fix_high", "fix_none")}
    rows = []
    for p in paths:
        try:
            r = compare(Path(p))
        except Exception as exc:   # report and continue: one bad file must not hide the rest
            print(f"!! {p}: {exc}")
            continue
        rows.append(r)
        for k in tot:
            tot[k] += r[k] if isinstance(r[k], int) else len(r[k])
        print(f"\n== {r['file']}: {r['pinned']} pinned, ref {r['ref_pkgs']} vulnerable pkgs, ours {r['our_pkgs']}")
        for k in ("pkg_fp", "pkg_fn", "adv_fp", "adv_fn", "fix_low", "fix_none", "fix_high"):
            for item in r[k]:
                print(f"   {k:9} {item}")
    def prf(tp, fp, fn):
        p = tp / (tp + fp) if tp + fp else 1.0
        rc = tp / (tp + fn) if tp + fn else 1.0
        return p, rc
    pp, pr = prf(tot["pkg_tp"], tot["pkg_fp"], tot["pkg_fn"])
    ap, ar = prf(tot["adv_tp"], tot["adv_fp"], tot["adv_fn"])
    print("\n=== TOTAL vs pip-audit ===")
    print(f"packages:   tp={tot['pkg_tp']} fp={tot['pkg_fp']} fn={tot['pkg_fn']}  precision={pp:.3f} recall={pr:.3f}")
    print(f"advisories: tp={tot['adv_tp']} fp={tot['adv_fp']} fn={tot['adv_fn']}  precision={ap:.3f} recall={ar:.3f}")
    n = tot["fix_ok"] + tot["fix_low"] + tot["fix_none"]
    print(f"fix target: {tot['fix_ok']}/{n} chosen versions clear every advisory pip-audit reports "
          f"(checked against OSV); still affected={tot['fix_low']}; no safe version={tot['fix_none']}")
    out = ROOT / "eval" / "results" / "detection.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"total": tot, "files": rows}, indent=1))


if __name__ == "__main__":
    main(sys.argv[1:])
