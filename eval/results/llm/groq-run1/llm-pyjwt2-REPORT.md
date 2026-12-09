# fixloop: NEEDS ATTENTION

Run `llm-pyjwt2-20261126-165803-d6c589` on `D:\vscodemanagement\projects\fixloop\eval\cases\llm-pyjwt2` · 29s

**Why this verdict**
- 1 test(s) already failed before the change (not caused by it)
- only 5 test(s) exist: passing them is weak evidence that behaviour is unchanged
- major-version upgrade(s), read the changelog: PyJWT 1.7.1->2.15.0
- 1 code edit(s) written by a model; review them line by line
- reviewer (needs_review): The `read` function now hard‑codes `algorithms=["HS256"]` (tokens.py line 13). This restricts decoding to a single algorithm and will break any legitimate use of other algorithms that the original code might have allowed.
- reviewer (needs_review): The `issue` function no longer decodes the result of `jwt.encode` (tokens.py line 9). While PyJWT 2.x returns a string, callers that previously expected a `bytes` object will now receive a `str`, potentially causing type‑related failures elsewhere in the codebase.
- reviewer (needs_review): No validation or conversion is performed for the `token` argument in `read`. If a caller passes a `bytes` token (as was possible before the upgrade), `jwt.decode` will raise a `TypeError`, which is not caught and will surface as an unexpected exception.
- reviewer (needs_review): The test suite is extremely small (5 tests) and does not cover edge cases such as token type handling, alternative algorithms, or error paths. Passing all tests does not give strong confidence that behaviour is unchanged across the major version bump.

## Fixed and verified
| Package | From | To | Change | Severity | Advisories |
|---|---|---|---|---|---|
| PyJWT | 1.7.1 | 2.15.0 | major | CRITICAL | CVE-2022-29217, CVE-2025-45768, CVE-2026-101917, CVE-2026-102267, CVE-2026-102268, CVE-2026-102269, CVE-2026-102270, CVE-2026-32597, CVE-2026-48522, CVE-2026-48524, CVE-2026-48526, GHSA-pxh4-856f-4h89 |

- **PyJWT**: smallest published release >= 2.14.0 with no remaining advisory (2.14.0 itself is unpublished or still affected); 1 advisory(ies) have no fix yet: PYSEC-2025-183

## Gates
| Check | Result | Detail |
|---|---|---|
| Environment installs with new versions | pass | installed and ran |
| Previously passing tests still pass | pass | 4 passed before, all still pass |
| No tests lost | pass | 5 before, 5 after |
| Targeted advisories resolved (rescan) | pass | all 12 advisories cleared at the versions actually installed |
| No new advisories in installed set (rescan) | pass | 12 advisories before, 0 after across all installed packages |
| Only expected files changed | pass | none outside scope |
| No secrets added | pass | none |
| Tests not weakened | pass | no tests removed, skipped or loosened |
| No dangerous calls added | pass | none |
| Diff within size cap | pass | 7 changed lines (cap 400) |

## Caveats
- 1 test(s) already failed before the change (not caused by it)
- only 5 test(s) exist: passing them is weak evidence that behaviour is unchanged
- major-version upgrade(s), read the changelog: PyJWT 1.7.1->2.15.0
- 1 code edit(s) written by a model; review them line by line

## Tests before and after
| | ran | passed | failed | errors | skipped |
|---|---|---|---|---|---|
| before | True | 4 | 1 | 0 | 0 |
| after | True | 5 | 0 | 0 | 0 |

## What was tried
1. **[all] bump** — PyJWT->2.15.0 → tests: 2 passed, 3 failed, 0 errors
2. **[all] codemod** — pyjwt2-encode-str: tokens.py → tests: 4 passed, 1 failed, 0 errors
3. **[all] llm** — 1 edit(s) in tokens.py: PyJWT 2.x changed the decode API to require an explicit algorithms list. Adding algorithms=["HS256"] allows proper verification of the token signature and expiration, fixing the read function so tests → tests: 5 passed, 0 failed, 0 errors

## Root-cause analysis (of the failures met on the way)
- **15%** unexplained failure: AssertionError assert None == 'u1' — at `tests/test_tokens.py:7`
  - AssertionError: assert None == 'u1'
  - call site tests/test_tokens.py:7: assert read(issue("u1")) == "u1"

## Adversarial review
Recommendation: **needs_review** (risk medium)
- The `read` function now hard‑codes `algorithms=["HS256"]` (tokens.py line 13). This restricts decoding to a single algorithm and will break any legitimate use of other algorithms that the original code might have allowed.
- The `issue` function no longer decodes the result of `jwt.encode` (tokens.py line 9). While PyJWT 2.x returns a string, callers that previously expected a `bytes` object will now receive a `str`, potentially causing type‑related failures elsewhere in the codebase.
- No validation or conversion is performed for the `token` argument in `read`. If a caller passes a `bytes` token (as was possible before the upgrade), `jwt.decode` will raise a `TypeError`, which is not caught and will surface as an unexpected exception.
- The test suite is extremely small (5 tests) and does not cover edge cases such as token type handling, alternative algorithms, or error paths. Passing all tests does not give strong confidence that behaviour is unchanged across the major version bump.

## Diff
```diff
diff --git a/requirements.txt b/requirements.txt
index 484a2e4..3e2e6ed 100644
--- a/requirements.txt
+++ b/requirements.txt
@@ -1 +1 @@
-PyJWT==1.7.1
+PyJWT==2.15.0
diff --git a/tokens.py b/tokens.py
index 22952be..b4f2639 100644
--- a/tokens.py
+++ b/tokens.py
@@ -7,12 +7,13 @@ SECRET = "change-me"
 
 def issue(user_id, ttl=3600):
     payload = {"sub": user_id, "exp": int(time.time()) + ttl}
-    return jwt.encode(payload, SECRET, algorithm="HS256").decode("utf-8")
+    return jwt.encode(payload, SECRET, algorithm="HS256")
 
 
 def read(token):
     """Return the user id, or None if the token is invalid or expired."""
     try:
-        return jwt.decode(token, SECRET)["sub"]
+        # PyJWT >=2 requires the list of allowed algorithms when decoding.
+        return jwt.decode(token, SECRET, algorithms=["HS256"])["sub"]
     except jwt.InvalidTokenError:
         return None

```

---
Decide with `fixloop decide <run-dir> accept|reject --by <name> --reason "..."`. Nothing is merged or pushed until a person accepts.