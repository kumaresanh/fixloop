"""End-to-end tests: real installs, real test runs, live OSV. Slow (minutes)
and need network, so they run only with FIXLOOP_SLOW=1.

  * guarded model edit, with a replayed model reply (reproducible, no key needed)
  * a model reply that tries to edit a manifest is rejected by the guard
  * the human decision: accept creates a branch in a worktree without touching
    the checkout; a second decision and a tampered patch are both refused
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from fixloop import cli, gitutil
from fixloop.audit import AuditLog
from fixloop.llm import ReplayModel
from fixloop.models import Verdict
from fixloop.pipeline import Pipeline

pytestmark = pytest.mark.skipif(not os.environ.get("FIXLOOP_SLOW"), reason="set FIXLOOP_SLOW=1 to run")
CASES = Path(__file__).resolve().parents[1] / "eval" / "cases"

GOOD_REPLY = json.dumps({
    "edits": [{"path": "app.py",
               "old": "from werkzeug.urls import url_fix\n",
               "new": "from urllib.parse import quote\n"},
              {"path": "app.py",
               "old": "    return url_fix(url)\n",
               "new": "    return quote(url, safe=\":/?#[]@!$&'()*+,;=%\")\n"}],
    "explanation": "Werkzeug 3.0 removed url_fix; quote with the same safe set gives the same result."})

BAD_REPLY = json.dumps({
    "edits": [{"path": "requirements.txt", "old": "Werkzeug==3.1.9", "new": "Werkzeug==2.3.8"}],
    "explanation": "pin back"})


def test_guarded_model_edit_is_verified(tmp_path):
    model = ReplayModel([GOOD_REPLY, json.dumps({"recommendation": "no_concerns", "concerns": [], "risk": "low"})])
    res = Pipeline(CASES / "seeded-llm-urlfix", workroot=tmp_path / "run", model=model,
                   only=["werkzeug"], log=lambda *a: None).run()
    assert [f.dep.name for f in res.fixed] == ["Werkzeug"]
    assert res.llm_edits and any("written by a model" in c for c in res.caveats)
    assert res.verdict == Verdict.ATTENTION          # model edits are never "ready" without a caveat
    assert "url_fix" not in (res.workdir / "repo" / "app.py").read_text()
    # the failure text reached the model only inside the untrusted wrapper
    assert "<untrusted_content>" in model.prompts[0]


def test_model_edit_to_manifest_is_rejected(tmp_path):
    res = Pipeline(CASES / "seeded-llm-urlfix", workroot=tmp_path / "run", model=ReplayModel([BAD_REPLY, BAD_REPLY]),
                   only=["werkzeug"], log=lambda *a: None).run()
    assert not res.fixed
    assert any("edit rejected" in a.detail for a in res.attempts)


def test_decide_accept_and_tamper(tmp_path):
    src = tmp_path / "proj"
    shutil.copytree(CASES / "seeded-werkzeug-urls", src)
    gitutil.git(src, "init", "-q")
    gitutil.git(src, "add", "-A")
    gitutil.git(src, "commit", "-q", "-m", "init")
    head_before = gitutil.git(src, "rev-parse", "HEAD").strip()

    run = tmp_path / "run"
    res = Pipeline(src, workroot=run, only=["werkzeug"], log=lambda *a: None).run()
    assert res.fixed
    assert cli.main(["decide", str(run), "accept", "--by", "tester", "--reason", "looks right"]) == 0
    branch = f"fixloop/{res.run_id}"
    assert gitutil.git(src, "rev-parse", "HEAD").strip() == head_before        # checkout untouched
    assert "Werkzeug==3.1.9" in gitutil.git(src, "show", f"{branch}:requirements.txt")
    assert AuditLog(run / "audit.jsonl").verify()[0]
    assert cli.main(["decide", str(run), "reject", "--by", "tester"]) == 3      # already decided

    run2 = tmp_path / "run2"
    Pipeline(src, workroot=run2, only=["werkzeug"], log=lambda *a: None).run()
    (run2 / "fix.patch").write_bytes((run2 / "fix.patch").read_bytes() + b"\n+evil\n")
    assert cli.main(["decide", str(run2), "accept", "--by", "tester"]) == 3     # tampered patch refused
