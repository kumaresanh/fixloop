"""Triage accuracy on real failures captured from fixloop runs on real code
(flasky, Flask 2.2 + Werkzeug 3, the Werkzeug url_quote case).

Each fixture is the pytest junit report of one failing attempt. The label
(what really caused it) was set by reading the traceback by hand, before
scoring. Scored: right package blamed, right library/"via" named, right
project location, and no blame when nothing upgraded is at fault.

usage: python eval/triage_eval.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from fixloop.runner import parse_junit   # noqa: E402
from fixloop.triage import triage        # noqa: E402

FIX = ROOT / "eval" / "fixtures" / "triage"

FLASKY_PINS = {"alembic", "bleach", "blinker", "click", "dominate", "flask", "flask-bootstrap", "flask-httpauth",
               "flask-login", "flask-mail", "flask-migrate", "flask-moment", "flask-pagedown", "flask-sqlalchemy",
               "flask-wtf", "html5lib", "itsdangerous", "jinja2", "mako", "markdown", "markupsafe", "python-dateutil",
               "python-dotenv", "python-editor", "six", "sqlalchemy", "visitor", "webencodings", "werkzeug", "wtforms",
               "certifi", "chardet", "coverage", "faker", "httpie", "idna", "pygments", "requests", "selenium", "urllib3"}
FLASKY_UP = {"flask": ("0.12.2", "3.1.3"), "werkzeug": ("0.12.2", "3.1.9"), "jinja2": ("2.9.6", "3.1.6"),
             "sqlalchemy": ("1.1.11", "1.3.0"), "markupsafe": ("1.1.1", "2.1.1"), "itsdangerous": ("0.24", "2.2.0")}

# fixture: (upgrades in that attempt, pinned, expected)
CASES = {
    "wzurls-attempt1": ({"werkzeug": ("2.3.8", "3.1.9")}, {"flask", "werkzeug"},
                        {"package": "werkzeug", "via": None, "location": "app.py:2"}),
    "flask22-attempt1": ({"werkzeug": ("2.2.3", "3.1.9")}, {"flask", "werkzeug"},
                         {"package": "werkzeug", "via": "flask"}),
    "flasky-all-1": (FLASKY_UP, FLASKY_PINS, {"package": None, "via": "dominate"}),
    "flasky-all-2": (FLASKY_UP, FLASKY_PINS, {"package": "jinja2", "via": "flask-moment"}),
    "flasky-all-5": (FLASKY_UP, FLASKY_PINS, {"package": "sqlalchemy", "via": None, "inside": True}),
    "flasky-all-6": (FLASKY_UP, FLASKY_PINS, {"package": "flask", "via": "flask-sqlalchemy"}),
    "flasky-all-8": (FLASKY_UP, FLASKY_PINS, {"package": "flask", "via": "flask-login"}),
    "flasky-baseline": ({}, FLASKY_PINS, {"package": None, "via": "werkzeug"}),
    "flasky-all-11": (FLASKY_UP, FLASKY_PINS, {"package": None, "via": None, "location": "config.py:45", "blame": False}),
}


def main() -> int:
    rows, score, total = [], 0, 0
    repo = ROOT / "eval" / "cases" / "flasky"
    for name, (ups, pins, exp) in CASES.items():
        run = parse_junit(FIX / f"{name}.xml")
        run.ran = True
        r = repo if name.startswith("flasky") else ROOT / "eval" / "cases" / (
            "seeded-werkzeug-urls" if name.startswith("wz") else "seeded-flask22-coupgrade")
        for tid, m in run.messages.items():
            run.messages[tid] = m.replace("{REPO}", str(r))
        hyps = triage(run, r, ups, [], None, pins)
        top = hyps[0] if hyps else None
        checks = {
            "package": (top.package if top else None) == exp.get("package"),
            "via": (top.via if top else None) == exp.get("via"),
        }
        if "location" in exp:
            checks["location"] = bool(top and top.location and top.location.replace("\\", "/") == exp["location"])
        if "inside" in exp:
            checks["inside"] = bool(top and top.inside) == exp["inside"]
        if exp.get("blame") is False:
            checks["no false blame"] = bool(top) and top.package is None and top.confidence <= 0.4
        ok = all(checks.values())
        score += ok
        total += 1
        rows.append({"fixture": name, "ok": ok, "checks": checks, "top": top.__dict__ if top else None})
        print(f"{'OK  ' if ok else 'MISS'} {name:18} [{', '.join(k for k, v in checks.items() if not v) or 'all checks'}]"
              f"  -> {top.cause[:90] if top else '-'} ({top.confidence:.0%})" if top else "")
    print(f"\ntriage: {score}/{total} failures attributed correctly")
    (ROOT / "eval" / "results").mkdir(exist_ok=True)
    (ROOT / "eval" / "results" / "triage.json").write_text(json.dumps(rows, indent=1, default=str))
    return 0 if score == total else 1


if __name__ == "__main__":
    sys.exit(main())
