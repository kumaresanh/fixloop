# fixloop: ESCALATED TO A PERSON

Run `llm-pyjwt2-20261126-164343-3aba1c` on `D:\vscodemanagement\projects\fixloop\eval\cases\llm-pyjwt2` · 355s

**Why this verdict**
- no finding could be fixed and verified
- A fix was verified: every upgrade was set aside or failed

## Gates
| Check | Result | Detail |
|---|---|---|
| A fix was verified | FAIL | every upgrade was set aside or failed |

## Tests before and after
| | ran | passed | failed | errors | skipped |
|---|---|---|---|---|---|
| before | True | 4 | 1 | 0 | 0 |
| after | True | 4 | 1 | 0 | 0 |

## What was tried
1. **[all] bump** — PyJWT->2.15.0 → tests: 2 passed, 3 failed, 0 errors
2. **[all] codemod** — pyjwt2-encode-str: tokens.py → tests: 4 passed, 1 failed, 0 errors
3. **[all] llm** — model step failed: no Gemini answer within 300s: gemini-flash-latest: 503; gemini-flash-latest: quota; gemini-3.8-flash: quota; gemini-3.7-flash: quota; gemini-3.6-flash: ReadTimeout; gemini-3.6-flash: 503

## Root-cause analysis
- **15%** unexplained failure: AssertionError assert None == 'u1' — at `tests/test_tokens.py:7`
  - AssertionError: assert None == 'u1'
  - call site tests/test_tokens.py:7: assert read(issue("u1")) == "u1"

## How far the full upgrade got
3 step(s); repaired automatically on the way:
- pyjwt2-encode-str: tokens.py
- model step failed: no Gemini answer within 300s: gemini-flash-latest: 503; gemini-flash-latest: quota; gemini-3.8-flash: quota; gemini-3.7-flash: quota; gemini-3.6-flash: ReadTimeout; gemini-3.6-flash: 503

**Stopped at:** unexplained failure: AssertionError assert None == 'u1' — at `tests/test_tokens.py:7`
  - AssertionError: assert None == 'u1'
  - call site tests/test_tokens.py:7: assert read(issue("u1")) == "u1"
  - this needs a code change: run with model credentials for a guarded, verified edit, or make it by hand and re-run

## Escalated (needs a person)
- **PyJWT 1.7.1** (CRITICAL; GHSA-2gx3-rcp4-g85q, GHSA-752w-5fwx-jx9f, GHSA-9v7f-9g4p-ffgj, GHSA-ffc3-869f-jxw9): unexplained failure: AssertionError assert None == 'u1'

---
Decide with `fixloop decide <run-dir> accept|reject --by <name> --reason "..."`. Nothing is merged or pushed until a person accepts.