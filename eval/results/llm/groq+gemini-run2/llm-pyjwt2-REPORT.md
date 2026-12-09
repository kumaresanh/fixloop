# fixloop: NEEDS ATTENTION

Run `llm-pyjwt2-20261126-171020-d951a6` on `D:\vscodemanagement\projects\fixloop\eval\cases\llm-pyjwt2` · 34s

**Why this verdict**
- 1 test(s) already failed before the change (not caused by it)
- only 5 test(s) exist: passing them is weak evidence that behaviour is unchanged
- major-version upgrade(s), read the changelog: PyJWT 1.7.1->2.15.0
- 1 code edit(s) written by a model; review them line by line
- reviewer (needs_review): Only five tests exist, and one of them was failing before the change. Passing a tiny test suite is weak evidence that the upgrade to PyJWT 2.15.0 hasn't introduced regressions (see the "Caveats" section).
- reviewer (needs_review): The upgrade is a major version bump (1.7.1 → 2.15.0). PyJWT 2.x changed the return type of ``jwt.encode`` (now returns a string) and altered default verification behavior. The diff only updates the encode call but does not verify that other parts of the codebase that may rely on the old bytes return type still work.
- reviewer (needs_review): The new ``read`` implementation catches only ``jwt.exceptions.InvalidTokenError``. While most decode errors inherit from this, other exceptions such as ``jwt.exceptions.InvalidAlgorithmError`` (if a token with an unexpected algorithm is supplied) are subclasses of ``InvalidTokenError`` and will be caught, but any future PyJWT‑specific exceptions that do not inherit from ``InvalidTokenError`` would
- reviewer (needs_review): The function now returns ``payload.get("sub")`` which yields ``None`` for tokens that lack a ``sub`` claim. Previously the code accessed ``payload["sub"]`` which would raise a ``KeyError`` and be caught, also resulting in ``None``. The semantic difference is subtle but could affect callers that distinguish between a missing claim and an invalid token.
- reviewer (needs_review): No explicit tests for edge‑cases such as expired tokens, tokens with an unexpected algorithm, or malformed tokens are present. The change relies on the new ``algorithms=["HS256"]`` restriction to mitigate the "none" algorithm issue, but without tests this cannot be verified.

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
| Diff within size cap | pass | 20 changed lines (cap 400) |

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
3. **[all] llm** — 1 edit(s) in tokens.py: pyjwt 2.x requires specifying allowed algorithms when decoding; without it tokens with 'none' algorithm are accepted, causing the read function to return None for valid tokens. Updated read() to call  → tests: 5 passed, 0 failed, 0 errors

## Root-cause analysis (of the failures met on the way)
- **15%** unexplained failure: AssertionError assert None == 'u1' — at `tests/test_tokens.py:7`
  - AssertionError: assert None == 'u1'
  - call site tests/test_tokens.py:7: assert read(issue("u1")) == "u1"

## Adversarial review
Recommendation: **needs_review** (risk medium)
- Only five tests exist, and one of them was failing before the change. Passing a tiny test suite is weak evidence that the upgrade to PyJWT 2.15.0 hasn't introduced regressions (see the "Caveats" section).
- The upgrade is a major version bump (1.7.1 → 2.15.0). PyJWT 2.x changed the return type of ``jwt.encode`` (now returns a string) and altered default verification behavior. The diff only updates the encode call but does not verify that other parts of the codebase that may rely on the old bytes return type still work.
- The new ``read`` implementation catches only ``jwt.exceptions.InvalidTokenError``. While most decode errors inherit from this, other exceptions such as ``jwt.exceptions.InvalidAlgorithmError`` (if a token with an unexpected algorithm is supplied) are subclasses of ``InvalidTokenError`` and will be caught, but any future PyJWT‑specific exceptions that do not inherit from ``InvalidTokenError`` would
- The function now returns ``payload.get("sub")`` which yields ``None`` for tokens that lack a ``sub`` claim. Previously the code accessed ``payload["sub"]`` which would raise a ``KeyError`` and be caught, also resulting in ``None``. The semantic difference is subtle but could affect callers that distinguish between a missing claim and an invalid token.
- No explicit tests for edge‑cases such as expired tokens, tokens with an unexpected algorithm, or malformed tokens are present. The change relies on the new ``algorithms=["HS256"]`` restriction to mitigate the "none" algorithm issue, but without tests this cannot be verified.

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
index 22952be..ba87267 100644
--- a/tokens.py
+++ b/tokens.py
@@ -7,12 +7,22 @@ SECRET = "change-me"
 
 def issue(user_id, ttl=3600):
     payload = {"sub": user_id, "exp": int(time.time()) + ttl}
-    return jwt.encode(payload, SECRET, algorithm="HS256").decode("utf-8")
+    return jwt.encode(payload, SECRET, algorithm="HS256")
 
 
 def read(token):
-    """Return the user id, or None if the token is invalid or expired."""
+    """Return the user id, or ``None`` if the token is invalid, has an unexpected algorithm, or is expired.
+
+    The newer ``pyjwt`` versions require the list of accepted algorithms to be
+    supplied explicitly; otherwise a token signed with ``none`` would be
+    accepted.  We therefore restrict decoding to ``HS256`` (the algorithm used
+    by :func:`issue`).  Any exception raised by ``jwt.decode`` – including an
+    ``InvalidTokenError`` for bad signatures, an ``ExpiredSignatureError`` for
+    expired tokens, or a ``DecodeError`` for malformed tokens – results in
+    ``None`` being returned.
+    """
     try:
-        return jwt.decode(token, SECRET)["sub"]
-    except jwt.InvalidTokenError:
+        payload = jwt.decode(token, SECRET, algorithms=["HS256"])
+        return payload.get("sub")
+    except jwt.exceptions.InvalidTokenError:
         return None

```

---
Decide with `fixloop decide <run-dir> accept|reject --by <name> --reason "..."`. Nothing is merged or pushed until a person accepts.