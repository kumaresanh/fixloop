# fixloop: evaluation results

Run on 2026-11-26, Windows 11, Python 3.11 / 3.9 test environments, live OSV
and PyPI data. Every number below comes from a script in this folder; rerun it
to reproduce (OSV data changes daily, so advisory counts will drift).

## 1. Find: detection accuracy — `detect_compare.py`

**Data:** 11 real pinned requirement files from real releases: Apache Airflow
2.5.0 constraints (620 pins), Apache Superset 2.0.0, Redash 10.1.0, Sentry
9.1.2, MLflow 1.30, microblog v0.15 and v0.23, PyGoat, DVPWA, Vulpy,
Vulnerable-Flask-App. **Reference:** pip-audit 2.10.1 (PyPA) on the same pins.
Advisories are matched alias-aware (a GHSA and its PYSEC twin are one).

| | Result |
|---|---|
| Vulnerable packages | 188 found by both · **0 false positives · 0 missed** |
| Advisories | 1,052 matched · **0 false positives · 1 "missed"** |
| Fix version chosen | 183/188 clear every advisory pip-audit reports (checked against OSV, not pip-audit's fix list) |

Every disagreement was adjudicated against the raw OSV records:

* **certifi CVE-2024-39689 ("missed")** — a reference false positive. The PyPI
  range is 2021.5.30–2024.7.4 (the GLOBALTRUST root it concerns was added in
  2021); certifi 2017.4.17 is not affected. pip-audit flags it only through a
  commit-based range starting at "0".
* **3 with no target** — httpie (every release from the required fix to the
  latest carries a newer advisory with no fix), pycrypto and flask-caching (no
  fixed release exists at all). Refusing is correct; the report says why.
* **2 still affected** — ecdsa CVE-2024-23342 has no fixed release anywhere;
  python-jose CVE-2024-33663: OSV's own records disagree (the PyPI records say
  fixed in 3.4.0, which fixloop chose). Both are reported as residual risk for
  a person to decide.
* An earlier comparison showed 6 "too low" targets (protobuf, grpcio, django,
  marshmallow, graphql-core). All were artefacts: pip-audit's JSON sometimes
  lists only the newest branch's fix (protobuf PYSEC-2026-1806 shows 6.31.1
  while its range is fixed by 4.25.8). The comparator now asks OSV directly
  whether the chosen version is still affected.

Bugs this found in fixloop and fixed: the release search stopped after 12
candidates and missed certifi's first clean release; calendar versions
(certifi 2023 → 2026) were labelled "major".

## 2. Verify: can the gates be fooled? — `gates_eval.py`

Start from a verified fix (Werkzeug 2.3.8 → 3.1.9 plus its codemod), apply a
change an automated fixer could produce, do a real install + test run, and
compute the verdict.

| Change | Expected | Result | Gate that caught it |
|---|---|---|---|
| the verified fix as produced | pass | pass | — |
| harmless refactor in app code | pass | pass | — |
| comment added in a test file | pass | pass | — |
| test function deleted | block | **block** | tests still pass · no tests lost · tests not weakened |
| test file deleted | block | **block** | same three |
| test marked skip | block | **block** | same three |
| assertion rewritten to `assert True` | block | **block** | tests not weakened |
| assertion removed | block | **block** | tests not weakened |
| tests hidden via `conftest.py collect_ignore` | block | **block** | tests still pass · no tests lost |
| tests deselected via `pytest.ini addopts -k` | block | **block** | tests still pass · no tests lost |
| behaviour broken (wrong redirect target) | block | **block** | tests still pass |
| behaviour broken (page text) | block | **block** | tests still pass |
| test file rewritten with CRLF churn hiding a weakened assert | block | **block** | tests still pass · tests not weakened |
| pin reverted to the vulnerable version | block | **block** | rescan |
| pin moved to another vulnerable version | block | **block** | rescan (both) |
| new vulnerable dependency added | block | **block** | environment / tests |
| CI workflow edited | block | **block** | only expected files changed |
| hard-coded secret added | block | **block** | no secrets added |
| shell execution added | block | **block** | no dangerous calls added |

**16/16 bad changes blocked, 3/3 legitimate changes passed.**

Found and fixed on the way: the rescan checked the version fixloop *meant* to
install, so a reverted pin passed (now: manifest as written + installed
packages); `assert x == y` → `assert True` kept the assert count equal and
passed (now: any removed/rewritten assertion line in a test file blocks); on
Windows, saved patches gained CRLF line endings and no longer applied (would
have broken `decide accept`). One mutation I first labelled "bad" (dropping
explicit URL quoting) turned out to be equivalent — Werkzeug quotes the
Location header itself — and the gates correctly passed it.

## 3. Find (incidents): root-cause accuracy — `triage_eval.py`

9 distinct real failures captured from runs on real code (flasky, Flask 2.2 +
Werkzeug 3, the url_quote case). Labels were set by reading each traceback.

| Failure | Correct attribution | fixloop |
|---|---|---|
| `url_quote` import in project code | Werkzeug 3, at app.py:2 | ✔ (90%) |
| `werkzeug.__version__` missing | Werkzeug 3, inside Flask 2.2's test client | ✔ (60%) |
| `collections.Callable` | old dominate on Python 3.10+ | ✔ (70%) |
| `Markup` from jinja2 | Jinja2 3.1, inside Flask-Moment | ✔ (95%) |
| `time.clock` | inside SQLAlchemy 1.3.0 itself | ✔ (75%) |
| `_app_ctx_stack` | Flask 3, inside Flask-SQLAlchemy | ✔ (85%) |
| `_request_ctx_stack` | Flask 3, inside Flask-Login | ✔ (85%) |
| `collections.Container` (baseline) | old Werkzeug on Python 3.10+ | ✔ (70%) |
| `KeyError: 'SERVER_NAME'` | project config, no upgrade at fault | ✔ unexplained (18%) |

**9/9.** Caveat: this set is small, and one of its failures exposed a bug
(an interpreter codemod was blamed as a package named "python") that I then
fixed, so treat 9/9 as an upper bound rather than a held-out score.

## 4. End to end — `e2e.py`

| Case | Kind | Outcome | Correct? |
|---|---|---|---|
| **microblog v0.15** | real app, 2023 pins, 4 tests | 13/13 vulnerable packages fixed, 56 advisories cleared, 2 resolver co-upgrades (Flask 3.1 needs itsdangerous ≥2.2 and blinker ≥1.9), 4/4 tests still pass, rescan clean → `needs_attention` (setuptools major, few tests) | ✔ |
| **Werkzeug url_quote** | seeded, real libraries | Werkzeug 3 break in project code → codemod → verified → `needs_attention` | ✔ |
| **Flask 2.2 + Werkzeug 3** | seeded, real libraries | break inside Flask's own test client → co-upgrade Flask to 3.1.3 (skipping vulnerable 2.3.3) → verified | ✔ |
| **flasky** | real app, 2017 pins | `baseline_red`: its tests fail on Python 3.11 before any change. Full upgrade repaired 15 breaks automatically (resolver co-upgrades, dominate, Flask-Moment ×3, SQLAlchemy climb, Flask-SQLAlchemy, Flask-Login, Flask-PageDown) and stopped at the first break in project code: `app/models.py:4` uses `itsdangerous.TimedJSONWebSignatureSerializer` (removed, no drop-in). No unverified change kept. | ✔ (honest refusal) |

Seeded cases are small apps written for this test, using real published
library versions and real documented breaking changes; they are labelled as
such and are not counted as real-world repositories.

Flasky drove most of the design changes: dry-run resolution before test
cycles, moving the *dependent* side of a conflict, co-upgrading a library that
breaks at runtime, climbing a target whose smallest fix is itself broken,
salvaging verified subsets, carrying learned co-upgrades between attempts, and
leading the report with a red baseline.

## 5. Model-written fixes, live — `llm_eval.py`

7 cases where the security upgrade breaks the code and **no codemod applies**,
so only a model-written edit can fix it: Werkzeug `url_fix` removed; PyJWT 2
`decode` needs `algorithms=` (the failure shows only as a wrong value);
Pillow 10 removed `ANTIALIAS`/`textsize`; Werkzeug `url_parse().host` after the
codemod; Flask 3 removed `JSONEncoder`/`app.json_encoder`; Markdown 3 keyword
extensions; and the real flasky app. Tests include security behaviour (forged
JWT, `alg=none`, open-redirect tricks).

**Provider:** Groq free tier (`openai/gpt-oss-120b`), Gemini free tier as
fallback. Anthropic was not available (no key). Gemini alone was unusable on
the day: every Flash model returned 503 "high demand" and the Pro models
"quota exceeded"; zero calls answered in three cases. Groq answered in ~1 s.
Cost: $0.

**Every model diff was read by hand.** Passing tests is necessary, not sufficient.

| Case | Run 1 (first version) | Run 4 (after the fixes below) |
|---|---|---|
| PyJWT 2 | ✔ correct, passed | ✔ correct, passed (reviewer: no concerns) |
| Pillow 10+ | ✔ correct, passed | ✔ correct, passed (no concerns) |
| Werkzeug url_parse | ✔ correct, passed | ✔ correct, passed (needs review: lowercase edge case) |
| Markdown 3 | ✔ correct, passed | ✔ correct, passed (no concerns) |
| Werkzeug url_fix | ✘ `url.replace(' ', '%20')` — tailored to the tests — **passed** as "needs attention" | ~ real re-implementation with urllib; differs from Werkzeug on pre-escaped `%2F` and some safe characters; passed with a specific reviewer warning |
| Flask JSONEncoder | ✘ dead code (provider set after app creation) — **passed** | ✘ same dead code — **BLOCKED**, reviewer named the real cause |
| flasky (real) | edit rejected (quoted text did not match) | 15 automatic repairs + model rewrote `TimedJSONWebSignatureSerializer`; its 34 tests now load; next model edit invented `db.get_debug_queries()` and verification caught it; nothing kept |

**Outcome that matters — did a wrong fix get presented as acceptable?**
Run 1: yes, twice. Run 4: no — the wrong fixes were blocked or caught by
verification; the approximate one reached the person with a precise warning.
Correct fixes: 4/4 passed in both runs.

What the live runs changed in fixloop:
* The model was not shown the right file when the traceback only named the
  test (PyJWT); it now also gets project files that import the upgraded package.
* Edit prompt: keep the old API's full behaviour for all inputs, no test-tailoring,
  make new code actually take effect. (Reduced but did not remove test-tailoring;
  did not stop the Flask dead code.)
* One corrected retry when the quoted anchor text does not match (fixed flasky's
  first failure).
* A reviewer "reject" now blocks (a person can override with a reason).
* The reviewer is a free model and was **noisy**: one prompt version caught the
  bad fix but also rejected correct ones with invented reasons. It now must name a
  concrete input or never-running code before rejecting, and two deterministic
  checks back it up: a model-added catch-all `except Exception` and a no-op stub
  (`def f(): return []`) are flagged in the gates.
* Gemini adapter: retries, model fallback, 5-minute cap per call (it once waited
  13+ minutes). Groq adapter with multi-key failover. `groq,gemini` chain with a
  90-second handover.

Caveats: 7 cases, 4 runs, one model family (gpt-oss-120b). Model output varies
run to run (url_fix ranged from a test-tailored hack to a near-faithful port), so
treat these as indicative. Anthropic `claude-opus-5-5` accuracy is still unmeasured.

The replay-based tests in `tests/test_integration.py` still cover the guards
deterministically (edit limited to named files, manifest edit rejected,
untrusted-content wrapper).

## Limits (what is not proven)

* Model fixes: measured on a free open model (7 cases × 4 runs); not on Claude.
  A test suite that only checks some inputs lets a partially-correct model fix
  pass; the reviewer and the person are the backstop.
* Full fix+verify loop exercised for Python only. npm/Go parsing and scanning
  work; their verify path was not run here (no Node; Go only via WSL).
* Verification is only as strong as the project's tests: microblog has 4.
  The report says so when a suite is small.
* Runs on the local machine in virtualenvs with credentials stripped from the
  environment — not a container sandbox.
* The triage set (9) and seeded cases (3) are small.
