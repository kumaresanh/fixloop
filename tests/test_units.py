from pathlib import Path

import pytest

from fixloop import codemods, risk, verdict, versions
from fixloop.audit import AuditLog
from fixloop.edits import Edit, EditError, apply_edits, apply_to_text
from fixloop.manifests import BumpError, bump, discover, parse_requirement_line
from fixloop.models import Dependency, Ecosystem, Gate, TestRun, Verdict
from fixloop.triage import triage

PY = Ecosystem.PYPI


# ---------------------------------------------------------------- versions
@pytest.mark.parametrize("v,events,exp", [
    ("1.0", [{"introduced": "0"}, {"fixed": "1.2"}], (True, "1.2")),
    ("1.2", [{"introduced": "0"}, {"fixed": "1.2"}], (False, None)),
    ("2.5", [{"introduced": "0"}, {"fixed": "1.2"}, {"introduced": "2.0"}, {"fixed": "2.6"}], (True, "2.6")),
    ("1.5", [{"introduced": "0"}, {"fixed": "1.2"}, {"introduced": "2.0"}, {"fixed": "2.6"}], (False, None)),
    # unsorted events must still be read correctly
    ("2.5", [{"introduced": "2.0"}, {"fixed": "2.6"}, {"introduced": "0"}, {"fixed": "1.2"}], (True, "2.6")),
    ("3.0", [{"introduced": "1.0"}, {"last_affected": "3.0"}], (True, None)),
    ("3.1", [{"introduced": "1.0"}, {"last_affected": "3.0"}], (False, None)),
    ("9.0", [{"introduced": "1.0"}], (True, None)),
    ("1.0rc1", [{"introduced": "0"}, {"fixed": "1.0"}], (True, "1.0")),
])
def test_in_range_pypi(v, events, exp):
    assert versions.in_range(v, events, PY) == exp


def test_semver_prerelease_order():
    s = versions.sort(["1.0.0", "1.0.0-rc.1", "1.0.0-alpha", "0.9.9", "1.0.1"], Ecosystem.NPM)
    assert s == ["0.9.9", "1.0.0-alpha", "1.0.0-rc.1", "1.0.0", "1.0.1"]
    assert versions.compare("v1.10.0", "v1.9.3", Ecosystem.GO) == 1


def test_upgrade_kind():
    assert versions.upgrade_kind("2.10", "3.1.6", PY) == "major"
    assert versions.upgrade_kind("2.19.0", "2.32.4", PY) == "minor"
    assert versions.upgrade_kind("0.4.1", "0.5.0", Ecosystem.NPM) == "major"   # 0.x minor may break


# ---------------------------------------------------------------- manifests
@pytest.mark.parametrize("line,exp", [
    ("flask==2.0.1", ("flask", "==2.0.1", "2.0.1")),
    ("Jinja2[i18n] == 2.10 ; python_version > '3'  # templating", ("Jinja2", "==2.10", "2.10")),
    ("requests>=2.0", ("requests", ">=2.0", "")),
    ("urllib3==1.26.* ", ("urllib3", "==1.26.*", "")),
    ("-r base.txt", None), ("# comment", None), ("git+https://x/y.git#egg=z", None),
    ("pkg @ https://example.com/pkg.whl", None),
    ("cryptography==3.2 --hash=sha256:abc \\", ("cryptography", "==3.2", "3.2")),
])
def test_requirement_lines(line, exp):
    assert parse_requirement_line(line) == exp


def test_discover_and_bump(tmp_path: Path):
    (tmp_path / "requirements.txt").write_bytes(b"Flask==0.12.2\r\nrequests>=2\r\njinja2==2.10 # pinned\r\n")
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=["Flask==0.12.2", "pyyaml>=5"]\n')
    deps = discover(tmp_path)
    pinned = {(d.name, d.version, d.manifest) for d in deps if d.pinned}
    assert ("Flask", "0.12.2", "requirements.txt") in pinned and ("Flask", "0.12.2", "pyproject.toml") in pinned
    assert not any(d.name == "requests" and d.pinned for d in deps)
    flask = next(d for d in deps if d.name == "Flask")
    changed = bump(tmp_path, flask, "2.3.3")
    assert sorted(changed) == ["pyproject.toml", "requirements.txt"]
    raw = (tmp_path / "requirements.txt").read_bytes()
    assert raw == b"Flask==2.3.3\r\nrequests>=2\r\njinja2==2.10 # pinned\r\n"   # CRLF and comments kept
    assert '"Flask==2.3.3"' in (tmp_path / "pyproject.toml").read_text()
    with pytest.raises(BumpError):
        bump(tmp_path, Dependency("requests", "2.0", PY, "requirements.txt"), "2.32.0")


def test_lockfiles(tmp_path: Path):
    (tmp_path / "package-lock.json").write_text('{"lockfileVersion":3,"packages":{"":{"name":"app"},'
                                                '"node_modules/lodash":{"version":"4.17.20"},'
                                                '"node_modules/a/node_modules/minimist":{"version":"1.2.0"}}}')
    (tmp_path / "go.mod").write_text("module x\n\nrequire (\n\tgolang.org/x/net v0.7.0\n\tgithub.com/a/b v1.2.3 // indirect\n)\n")
    deps = {(d.name, d.version, d.direct) for d in discover(tmp_path)}
    assert ("lodash", "4.17.20", True) in deps and ("minimist", "1.2.0", False) in deps
    assert ("golang.org/x/net", "v0.7.0", True) in deps and ("github.com/a/b", "v1.2.3", False) in deps


# -------------------------------------------------------------------- edits
def test_edit_exact_and_ambiguous():
    src = "a = 1\nb = 2\na = 1\n"
    with pytest.raises(EditError, match="2 places"):
        apply_to_text(src, Edit("f.py", "a = 1", "a = 3"))
    out, how = apply_to_text(src, Edit("f.py", "b = 2\na = 1", "b = 2\na = 9"))
    assert out == "a = 1\nb = 2\na = 9\n" and how == "exact"


def test_edit_indent_flexible():
    src = "def f():\n    if x:\n        return old(x)\n"
    out, how = apply_to_text(src, Edit("f.py", "if x:\n    return old(x)", "if x:\n    return new(x)"))
    assert out == "def f():\n    if x:\n        return new(x)\n" and how == "line_trimmed"


def test_edit_guards(tmp_path: Path):
    (tmp_path / "app.py").write_text("x = 1\n")
    (tmp_path / "requirements.txt").write_text("a==1\n")
    with pytest.raises(EditError, match="not an editable"):
        apply_edits(tmp_path, [Edit("requirements.txt", "a==1", "a==2")], None)
    with pytest.raises(EditError, match="outside"):
        apply_edits(tmp_path, [Edit("../evil.py", "x", "y")], None)
    with pytest.raises(EditError, match="not among"):
        apply_edits(tmp_path, [Edit("app.py", "x = 1", "x = 2")], {"other.py"})
    # all-or-nothing: second edit fails, first must not be written
    with pytest.raises(EditError):
        apply_edits(tmp_path, [Edit("app.py", "x = 1", "x = 2"), Edit("app.py", "zzz", "y")], None)
    assert (tmp_path / "app.py").read_text() == "x = 1\n"


# ----------------------------------------------------------------- codemods
def _cm(cid):
    return next(c for c in codemods.CODEMODS if c.id == cid)


def test_codemod_import_moves():
    src = "from flask import Flask, Markup, render_template  # web\nfrom werkzeug.urls import url_quote, url_parse as up\n"
    out = codemods.apply_codemod(codemods.apply_codemod(src, _cm("flask3-markup")), _cm("werkzeug3-urls"))
    assert "from flask import Flask, render_template  # web" in out
    assert "from markupsafe import Markup" in out
    assert "from urllib.parse import quote as url_quote, urlsplit as up" in out


def test_codemod_parenthesized_and_alias():
    src = "from jinja2 import (\n    Environment,\n    contextfunction,\n)\n"
    out = codemods.apply_codemod(src, _cm("jinja31-removed"))
    assert "from jinja2 import Environment" in out and "from jinja2 import pass_context as contextfunction" in out


def test_codemod_rewrites():
    assert codemods.apply_codemod("x = yaml.load(f)\n", _cm("pyyaml6-load")) == "x = yaml.safe_load(f)\n"
    assert codemods.apply_codemod("yaml.load(f, Loader=L)\n", _cm("pyyaml6-load")) == "yaml.load(f, Loader=L)\n"
    out = codemods.apply_codemod("a = np.float_(1); b = np.float64(2); c = np.NINF\n", _cm("numpy2-aliases"))
    assert out == "a = np.float64(1); b = np.float64(2); c = -np.inf\n"
    out = codemods.apply_codemod("t = jwt.encode({'a': 1}, k, algorithm='HS256').decode('utf-8')\n", _cm("pyjwt2-encode-str"))
    assert out == "t = jwt.encode({'a': 1}, k, algorithm='HS256')\n"
    assert codemods.apply_codemod("Retry(method_whitelist=['GET'])", _cm("urllib3-2-allowed-methods")) == "Retry(allowed_methods=['GET'])"


def test_codemod_relevance_requires_crossing_or_signature():
    up = {"werkzeug": ("2.2.3", "3.0.6")}
    sig = "ImportError: cannot import name 'url_quote' from 'werkzeug.urls'"
    assert [c.id for c, _ in codemods.relevant(up, sig)] == ["werkzeug3-urls"]
    # same signature, but an upgrade that does not cross 3.0 → not this codemod
    assert codemods.relevant({"werkzeug": ("3.0.1", "3.0.6")}, sig) == []


# ------------------------------------------------------------------- triage
def test_triage_blames_upgraded_package(tmp_path: Path):
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "views.py").write_text("import os\nfrom werkzeug.urls import url_quote\n")
    run = TestRun(ok=False, ran=False, note="test runner exited 2 without results", output_tail=(
        f'ImportError while importing test module.\nTraceback:\n  File "{tmp_path}/app/views.py", line 2, in <module>\n'
        "    from werkzeug.urls import url_quote\n"
        "E   ImportError: cannot import name 'url_quote' from 'werkzeug.urls' (/env/site-packages/werkzeug/urls.py)\n"))
    hyps = triage(run, tmp_path, {"Werkzeug": ("2.2.3", "3.0.6")})
    top = next(h for h in hyps if h.package == "werkzeug")
    assert top.location == "app/views.py:2"
    assert top.confidence >= 0.7
    assert any("werkzeug3-urls" in e for e in top.evidence)


def test_triage_does_not_force_unrelated_failure(tmp_path: Path):
    run = TestRun(ok=False, ran=True, failed={"t::x"}, messages={"t::x": "E   AssertionError: assert 2 == 3"})
    hyps = triage(run, tmp_path, {"requests": ("2.19.0", "2.32.4")})
    assert hyps and hyps[0].cause.startswith("unexplained") and hyps[0].confidence <= 0.35


# --------------------------------------------------------------- risk/verdict
DIFF_BAD = """diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml
--- a/.github/workflows/ci.yml
+++ b/.github/workflows/ci.yml
@@ -1 +1 @@
-run: pytest
+run: echo ok
diff --git a/tests/test_a.py b/tests/test_a.py
--- a/tests/test_a.py
+++ b/tests/test_a.py
@@ -1,3 +1,2 @@
-def test_x():
-    assert f() == 1
+@pytest.mark.skip
"""


def test_risk_catches_cheating():
    gates = {g.name: g for g in risk.check(DIFF_BAD, set())}
    assert not gates["Only expected files changed"].passed
    assert not gates["Tests not weakened"].passed


def test_verdict_model_cannot_raise():
    blocked = [Gate("x", False, "failed")]
    assert verdict.compute(blocked, {"recommendation": "no_concerns"}, [])[0] == Verdict.BLOCKED
    ok = [Gate("x", True, "ok")]
    assert verdict.compute(ok, None, [])[0] == Verdict.READY
    assert verdict.compute(ok, {"recommendation": "reject", "concerns": ["c"]}, [])[0] == Verdict.BLOCKED
    assert verdict.compute(ok, {"recommendation": "needs_review", "concerns": ["c"]}, [])[0] == Verdict.ATTENTION


def test_audit_chain_detects_tamper(tmp_path: Path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.write("one", x=1); log.write("two", x=2)
    assert log.verify()[0]
    lines = (tmp_path / "a.jsonl").read_text().splitlines()
    lines[0] = lines[0].replace('"x": 1', '"x": 5')
    (tmp_path / "a.jsonl").write_text("\n".join(lines) + "\n")
    assert not log.verify()[0]


# ------------------------------------------- regressions found on real repos
from fixloop.coupgrade import conflicts


def test_conflict_parser_real_uv_messages():
    msg = ("  cause: Because requests==2.18.2 depends on urllib3>=1.21.1,<1.23 and you require requests==2.18.2, "
           "we can conclude that you require urllib3>=1.21.1,<1.23.\n         And because you require urllib3==2.8.0, "
           "we can conclude that your requirements are unsatisfiable.")
    assert conflicts(msg) == [("requests", "urllib3", ">=1.21.1,<1.23")]
    msg2 = ("Because flask>=3.1.3 depends on itsdangerous>=2.2.0 and you require flask==3.1.3, we can conclude that "
            "you require itsdangerous>=2.2.0. And because you require itsdangerous==0.24, we can conclude")
    assert conflicts(msg2) == [("flask", "itsdangerous", ">=2.2.0")]


def _lib_failure(tmp_path, pkg_path, line, err):
    return TestRun(ok=False, ran=False, env_ok=True, failed={"t"}, messages={"t": (
        f"tests\test_a.py:5: in <module>\n    from app import x\n"
        f"C:\env\Lib\site-packages\{pkg_path}:{line}: in <module>\n    import thing\nE   {err}\n")})


def test_triage_blames_old_pinned_library_not_python(tmp_path):
    run = _lib_failure(tmp_path, "werkzeug\datastructures.py", 16,
                       "ImportError: cannot import name 'Container' from 'collections' (C:\py\collections\__init__.py)")
    h = triage(run, tmp_path, {}, [], None, {"werkzeug", "flask"})[0]
    assert h.package is None and h.via == "werkzeug" and "werkzeug" in h.cause


def test_triage_via_library_that_was_already_coupgraded(tmp_path):
    run = _lib_failure(tmp_path, "flask_moment.py", 3, "ImportError: cannot import name 'Markup' from 'jinja2' (x)")
    ups = {"jinja2": ("2.9.6", "3.1.6"), "flask-moment": ("0.5.1", "0.5.2")}
    h = triage(run, tmp_path, ups, [], None, {"jinja2", "flask-moment"}, {"Flask-Moment"})[0]
    assert h.package == "jinja2" and h.via == "flask-moment"


def test_calver_is_not_major():
    assert versions.upgrade_kind("2023.11.17", "2026.10.18", PY) == "calver"


# ------------------------------------------------------ gemini fallback logic
class _Resp:
    def __init__(self, code, body):
        self.status_code, self._b = code, body
        self.headers = {"content-type": "application/json"}

    def json(self):
        return self._b


def test_gemini_falls_through_quota_and_overload(monkeypatch):
    from fixloop import llm
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    m = llm.GeminiModel(models=["pro", "flash"])
    m.min_interval = 0
    replies = {"pro": [_Resp(429, {"error": {"message": "quota"}})],
               "flash": [_Resp(503, {"error": {}}),
                         _Resp(200, {"candidates": [{"content": {"parts": [{"text": "think", "thought": True},
                                                                             {"text": "answer"}]}}],
                                     "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 2}})]}
    monkeypatch.setattr(m, "_post", lambda model, body, budget=0: replies[model].pop(0))
    assert m.complete("s", "p") == "answer"          # thought parts are not returned as the answer
    assert m.used == ["flash"] and "pro" in m.dead   # quota model skipped for the rest of the run
    assert (m.input_tokens, m.output_tokens) == (10, 2)


# ------------------------------------------- provider chain, keys, excerpts
def test_chain_falls_back_to_next_provider():
    from fixloop.llm import ChainModel, ModelUnavailable, ReplayModel
    busy = ReplayModel([], name="busy")              # raises ModelUnavailable
    ok = ReplayModel(["fine"], name="ok")
    chain = ChainModel([busy, ok])
    assert chain.complete("s", "p") == "fine"


def test_openai_compat_drops_revoked_key_and_uses_next(monkeypatch):
    from fixloop import llm
    monkeypatch.setenv("GROQ_API_KEY", "k1")
    monkeypatch.setenv("GROQ_API_KEY_2", "k2")
    monkeypatch.setenv("FIXLOOP_GROQ_MODEL", "m")      # skip model discovery
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    m = llm.OpenAICompatModel("groq")
    seen = []

    class R:
        def __init__(self, code, body=None):
            self.status_code, self._b, self.text, self.headers = code, body or {}, "x", {}

        def json(self):
            return self._b

    def post(url, headers, json, timeout):
        key = headers["Authorization"].split()[-1]
        seen.append(key)
        if key == "k1":
            return R(401)
        return R(200, {"choices": [{"message": {"content": "done"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 1}})
    monkeypatch.setattr(m._httpx, "post", post)
    assert m.complete("s", "p") == "done"
    assert seen == ["k1", "k2"] and m.keys == ["k2"]


def test_excerpt_is_verbatim_and_focused():
    from fixloop.llm import excerpt
    from fixloop.edits import Edit, apply_to_text
    src = "\n".join([f"x{i} = {i}" for i in range(400)] + ["value = url_fix(raw)"] + [f"y{i} = {i}" for i in range(400)])
    ex = excerpt(src, {"url_fix"}, set(), 2000)
    assert len(ex) < len(src) and "value = url_fix(raw)" in ex and "omitted" in ex
    # an anchor quoted from the excerpt still applies to the real file
    out, _ = apply_to_text(src, Edit("f.py", "value = url_fix(raw)", "value = quote(raw)"))
    assert "value = quote(raw)" in out


def test_chain_gives_earlier_providers_short_deadlines(monkeypatch):
    from fixloop import llm
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("FIXLOOP_GROQ_MODEL", "m")
    monkeypatch.setenv("GEMINI_API_KEY", "g")
    chain = llm.build_model("groq,gemini")
    assert isinstance(chain, llm.ChainModel) and [m.name for m in chain.models] == ["groq", "gemini"]
    assert chain.models[0].deadline_s <= 90 < chain.models[1].deadline_s   # groq hands over fast; gemini is the last resort


def test_risk_flags_catch_all_and_noop_stub():
    diff = '''diff --git a/app/views.py b/app/views.py
--- a/app/views.py
+++ b/app/views.py
@@ -1,2 +1,9 @@
-from flask_sqlalchemy import get_debug_queries
+try:
+    from flask_sqlalchemy import get_debug_queries
+except ImportError:
+    def get_debug_queries():
+        """Fallback: no query recording."""
+        return []
+try:
+    x = 1
+except Exception:
+    pass
'''
    g = {x.name: x for x in risk.check(diff, set())}
    assert not g["No catch-all exception handler added"].passed
    assert not g["No no-op stub replacing a feature"].passed
    assert not g["No no-op stub replacing a feature"].blocking      # a caveat for the person, not a hard block
    clean = {x.name: x for x in risk.check(DIFF_BAD.replace("@pytest.mark.skip", "x = 2"), set())}
    assert clean["No no-op stub replacing a feature"].passed
