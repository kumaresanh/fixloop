# fixloop — design

Find a software problem, fix it, prove the fix works, and hand a person the
evidence to accept or reject. Nothing reaches a branch someone can merge
without passing every gate, and nothing merges without a human decision.

## 1. What each source project contributes

Studied from source (cloned 2026-11-26), not from READMEs alone.

| Project | What it does well (kept) | What it lacks (gap fixloop fills) |
|---|---|---|
| **OpenHands vulnerability-fixer** (TS, web UI) | Trivy scan → agent fixes → PR. Its prompt has a careful *direct vs transitive* dependency procedure and "regenerate every lockfile with the same tool version". | Prompt-only control: the LLM decides everything. No test run, no rescan, no proof. Puts the GitHub token in the git remote URL. |
| **ajayrahul11 vuln-remediation-agent** (Python, LangGraph) | Deterministic bump first, LLM only on retry. LLM diff may touch only files named in the build error, never the manifest, must pass `git apply --check`. Baseline test run; **deleted-test guard** (test count must not drop). OSV range resolution. Audit log. Escalate, never silently drop. | Explicitly does **not** rescan ("trusts your CI"). Needs JIRA/Postgres/Docker to run at all. Only incident type is "ticket says bump X". |
| **PR-Agent** (Python) | Deterministic risk checks on a diff (sensitive paths, destructive SQL, secrets, CI files). **Merge verdict rule: the model may veto a clean result but never raise a blocked one; a check that can't be evaluated fails.** Approval only if every input passes. | Reviews code; does not fix or run anything. |
| **HolmesGPT** (Python) | Agentic root-cause loop over read-only tools; refuses repeated identical tool calls; 294 eval fixtures graded against `expected_output`. | Diagnoses; does not change code or prove a fix. |
| **Aurora** (Python) | RCA → code-fix suggestion as **anchored search/replace edits** with a fuzzy replacer chain; human approves in UI before a PR is created. Public benchmark graded against injected root cause. | Fix is never built or tested before the human sees it. |
| **RunLore** (Go) | Confidence-scored root cause; **adversarial verify pass with a groundedness rule** (every cited fact must trace to tool output); learns from merged PRs; recall weighted by track record and fails closed. | Suggests fixes, never applies or tests them. |

Other platforms checked (web, 2026): Snyk Agent Fix and VulnBump score a fix
only when it is *secure and functional* — a test that fails while the
vulnerability is present plus a test that the original behaviour still works.
GitLab reports about 1 in 8 dependency updates is a breaking change. Veracode
Fix for SCA adapts call sites after an API change. These confirm the core
idea: **a fix without verification is a guess**.

## 2. The merged loop

```
           ┌──────── FIND ────────┐      ┌─ FIX ─┐      ┌──────── VERIFY ────────┐     ┌─ APPROVE ─┐
 repo ──▶  dependency scan (OSV) ──┐                    build + tests vs baseline
           code scan (rules)       ├──▶ plan ─▶ patch ─▶ test-count guard           ─▶ verdict ─▶ person
 failing   incident triage:        │        ▲           rescan: target gone,           │         accept / reject
 tests/CI  traceback + what-changed┘        │           nothing new introduced         │            │
                                            │           diff risk checks               │            ▼
                                            └── retry (bounded, guarded LLM edit) ◀────┘      branch + PR body
                                                         │                                    audit log, KB entry
                                                         └── escalate with evidence after N attempts
```

### Find
* **Dependencies**: parse manifests/lockfiles (requirements, pyproject,
  poetry.lock, Pipfile.lock, package-lock.json, go.mod), query OSV in batch,
  resolve *which installed version is in which affected range* and the
  smallest fixed version that clears **every** advisory on that package.
* **Incidents**: a failing test run or CI log. Parse tracebacks, separate
  project frames from library frames, map the exception to known breaking-change
  signatures, join with *what changed* (git diff of manifests and code since the
  last green commit). Output: ranked hypotheses, each with confidence and the
  evidence lines it rests on (RunLore/Holmes style). No hypothesis without evidence.

### Fix
1. **Deterministic first** (vuln-remediation-agent): edit the pin, nothing else.
2. **Known adaptations** from the knowledge base: code changes a human
   already approved for the same package upgrade (RunLore learning loop).
3. **Guarded LLM edit** only when 1–2 fail verification: anchored
   search/replace edits (Aurora), only on files named in the failure, never
   manifests/CI/secrets, untrusted text delimited and scanned for injection.

### Verify (the part the source projects skip)
A fix is accepted by the machine only if **all** hold:
1. The environment installs and the tests run in a fresh virtualenv with the new versions.
2. Every test that passed at baseline still passes, compared **per test id**
   (a skipped, deselected or hidden test counts as broken).
3. Test count ≥ baseline.
4. **Rescan of what is actually there**: the manifest as it now reads and the
   packages installed in the tested environment (not the version fixloop meant
   to install). Every fixable targeted advisory is gone; no package in the
   installed set gained an advisory; co-upgrades carry none.
5. Diff risk checks: no CI/workflow, secret or protected file; no removed or
   rewritten assertion; no added shell/eval/pickle calls; size cap.
6. Tests that already failed at baseline are allowed but listed. If *nothing*
   passed at baseline, nothing can be proven: verdict `baseline_red`.

### Repair order inside one attempt (changed after real-world testing)
Testing on real repos showed most breaks are not in the project's code but in
the dependency set. Cheapest and most certain first:
1. **resolve**: dry-run the resolver (`uv pip compile`, seconds) and clear
   conflicts before spending a test cycle — co-upgrade the package the
   resolver asks for, or the *dependent* whose old pin blocks it
   (requests 2.18 pinning urllib3<1.23).
2. **codemod**: known breaking change with a mechanical fix.
3. **kb**: an adaptation a person accepted before.
4. **co-upgrade**: a pinned library raises the error (Flask 2.2's test client
   reading `werkzeug.__version__`; a 2017 library importing
   `collections.Callable`): move that library, least-disruptive release first.
5. **climb**: the error is inside the upgraded package itself (SQLAlchemy 1.3.0
   calling `time.clock` on Windows): move the target to a later clean release.
6. **guarded model edit** on files the failure names.

If the full set still fails, **salvage**: low-risk upgrades together, then each
risky one on top, keeping only verified states. Co-upgrades learned in one
attempt carry into the next.

### Approve
* The verdict is computed from the gate results. A model opinion may only
  **downgrade** it (PR-Agent rule). A gate that could not run counts as failed.
* Verdicts: `ready_for_review` · `needs_attention` (passed with caveats, e.g.
  major-version jump) · `blocked` (a gate failed) · `escalated` (no fix found).
* The person gets one evidence bundle: findings, chosen versions and why,
  diff, baseline vs after test results, rescan before/after, risk checks,
  attempts made. `fixloop decide accept|reject` records the decision in a
  hash-chained audit log; accept creates the branch/commit and PR body; the
  decision (and the code adaptations) feed the knowledge base.

## 3. Safety rules
* The LLM never decides control flow; the pipeline does.
* Read-only until a human accepts. Tokens never go into URLs or logs.
* Every subprocess has a timeout; the work happens in a copy of the repo.
* Unknown ⇒ fail closed.

## 4. How accuracy is measured (eval/)
1. **Detection** vs two independent reference tools (pip-audit, osv-scanner) on
   real manifests from real repositories; disagreements adjudicated.
2. **Fix-version correctness**: chosen version re-queried against OSV must be
   clean and minimal.
3. **Gate accuracy**: a labelled set of good and bad patches (deleted tests,
   broken behaviour, vuln left in, new vuln added, CI file touched…) — the
   gates must block every bad one and pass every good one.
4. **End-to-end** on real projects with real vulnerable pins, including real
   breaking upgrades, measuring fixed / correctly-blocked / wrongly-passed.
5. **Triage** on real breaking-change failures: right cause and right file.
