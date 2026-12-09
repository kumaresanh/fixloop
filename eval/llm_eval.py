"""Live evaluation of the guarded model-edit step (claude-opus-5-5).

Every case is a real breaking change in a real library that no codemod covers,
so only a model-written edit can make the upgrade verify. Measured per case:
did a verified fix come out, how many model calls and tokens it took, what the
adversarial reviewer said. Each model-written diff is saved for human review:
passing tests is necessary, not sufficient.

usage: python eval/llm_eval.py [case ...]      (needs ANTHROPIC_API_KEY; costs money)
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import os                                                   # noqa: E402

from fixloop import llm                                    # noqa: E402
from fixloop.pipeline import Pipeline                     # noqa: E402

C = ROOT / "eval" / "cases"
OUT = ROOT / "eval" / "results" / "llm"
PROVIDER = os.environ.get("FIXLOOP_PROVIDER", "anthropic").lower()      # e.g. "gemini" or "gemini,groq"
# USD per million tokens: claude-opus-5-5; Gemini/Groq free tiers cost nothing
PRICE_IN, PRICE_OUT = (4.0, 20.0) if PROVIDER.startswith("anthropic") else (0.0, 0.0)

CASES = {
    "seeded-llm-urlfix": (["werkzeug"], "werkzeug.urls.url_fix removed in Werkzeug 3"),
    "llm-pyjwt2": (None, "PyJWT 2: decode needs algorithms=; failure only visible as a wrong value"),
    "llm-pillow10": (None, "Pillow 10 removed Image.ANTIALIAS and ImageDraw.textsize"),
    "llm-werkzeug-urlparse": (["werkzeug"], "codemod moves url_parse to urlsplit; .host then breaks (open-redirect guard)"),
    "llm-flask-jsonencoder": (None, "Flask 2.3+ removed flask.json.JSONEncoder / app.json_encoder"),
    "llm-markdown3": (None, "Markdown 3 requires extensions as a keyword"),
    "flasky": (None, "real 2017 app: itsdangerous TimedJSONWebSignatureSerializer removed, more may follow"),
}


def main(names: list[str]) -> int:
    for stream in (sys.stdout, sys.stderr):      # Windows console may be cp1252
        stream.reconfigure(errors="replace")
    if llm.build_model(PROVIDER) is None:
        print(f"cannot run: no credentials for {PROVIDER}")
        return 2
    global OUT
    OUT = OUT / PROVIDER.replace(",", "+")
    OUT.mkdir(parents=True, exist_ok=True)
    rows, total_cost = [], 0.0
    for name in names or list(CASES):
        only, what = CASES[name]
        model = llm.build_model(PROVIDER)
        reviewer = llm.review_model()
        work = Path(tempfile.mkdtemp(prefix=f"fl-llm-{name}-"))
        res = Pipeline(C / name, workroot=work, model=model, reviewer=reviewer, only=only,
                       max_model_calls=8 if name == "flasky" else 4, log=lambda *a: None).run()
        cost = model.input_tokens / 1e6 * PRICE_IN + model.output_tokens / 1e6 * PRICE_OUT
        total_cost += cost
        llm_steps = [a.detail for a in res.attempts if a.strategy.endswith("llm")]
        (OUT / f"{name}.patch").write_bytes(res.diff.encode("utf-8"))
        (OUT / f"{name}-REPORT.md").write_bytes((work / "REPORT.md").read_bytes())
        row = {"case": name, "what": what, "verdict": res.verdict.value,
               "fixed": [f"{f.dep.name} {f.dep.version}->{f.target_version}" for f in res.fixed],
               "model_edits": len(res.llm_edits), "llm_steps": llm_steps,
               "review": res.review, "calls": model.calls, "input_tokens": model.input_tokens,
               "output_tokens": model.output_tokens, "cost_usd": round(cost, 3), "seconds": round(res.duration_s),
               "provider": PROVIDER, "models_used": sorted(set(getattr(model, "used", [model.name])))}
        rows.append(row)
        (OUT / "results.json").write_text(json.dumps(rows, indent=1, default=str))
        verified = bool(res.fixed) and res.verdict.value in ("ready_for_review", "needs_attention")
        print(f"{'FIXED ' if verified else 'NOFIX '} {name:24} {res.verdict.value:16} edits={len(res.llm_edits)} "
              f"calls={model.calls} ${cost:.2f} {row['seconds']}s  review={(res.review or {}).get('recommendation')}")
        for s in llm_steps:
            print(f"        - {s[:160]}")
        (OUT / "results.json").write_text(json.dumps(rows, indent=1, default=str))
    fixed = sum(1 for r in rows if r["fixed"] and r["verdict"] in ("ready_for_review", "needs_attention"))
    print(f"\nmodel-fix: {fixed}/{len(rows)} produced a verified fix; total cost ${total_cost:.2f}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
