# fixloop

Find a software problem, fix it, **prove the fix works before it goes live**,
and let a person make the final decision.

fixloop merges the useful parts of six projects into one loop (details and
what was kept from each in [docs/DESIGN.md](docs/DESIGN.md)):

| Step | What happens | Taken from |
|---|---|---|
| **Find** | Vulnerable dependencies (OSV), or why a test run / CI log failed | vulnerability-fixer, HolmesGPT, RunLore |
| **Fix** | Smallest safe version, then known-break codemods, accepted past fixes, co-upgrades, guarded model edits | vuln-remediation-agent, Aurora |
| **Verify** | Fresh environment, per-test before/after comparison, rescan of what is *actually* installed, diff risk checks | vuln-remediation-agent, PR-Agent (+ the rescan none of them do) |
| **Approve** | One evidence report; the verdict comes from the checks (a model can only lower it); a person accepts or rejects | PR-Agent, RunLore, all |

## Desktop app (no terminal needed)

`dist\FixLoop\FixLoop.exe` (share it as `dist\FixLoop-windows.zip`): pick a
project folder or .zip, set options with checkboxes, press **Find and fix**,
watch the live console, then **Accept** or **Reject**. Only Git is needed on
the computer; Python and uv are bundled. Guide: [docs/APP.md](docs/APP.md).

To rebuild the .exe after changing the code:

```powershell
.venv\Scripts\pip install -e ".[app,build]"
```

```powershell
.venv\Scripts\python -m PyInstaller --noconfirm --windowed --name FixLoop --add-binary "$PWD\.venv\Scripts\uv.exe;." --collect-submodules fixloop --hidden-import anthropic --collect-data certifi --exclude-module tkinter --distpath dist --workpath build\pyi --specpath build fixloop_app.py
```

## Quick start (command line)

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[llm,dev]"
```

```powershell
.venv\Scripts\fixloop scan path\to\repo
```

```powershell
.venv\Scripts\fixloop run path\to\repo
```

`run` prints a verdict and the folder with the evidence: `REPORT.md` (also the
PR body), `fix.patch`, `evidence.json`, `audit.jsonl`. Nothing in your repo
changes. Then a person decides:

```powershell
.venv\Scripts\fixloop decide <run-folder> accept --by "your name" --reason "read the diff and changelog"
```

`accept` creates branch `fixloop/<run-id>` in a separate git worktree (your
checkout is untouched) and prints the push command. `reject` records why. Both
go into the hash-chained audit log; a tampered patch or log is refused.

Other commands: `fixloop triage <repo> [--log ci.log] [--upgrade pkg=OLD..NEW] [--since <rev>]`
explains a failing run; `fixloop audit <run-folder>` checks the log.

### Per-repo settings: `.fixloop.toml`

```toml
python = "3.11"                          # interpreter for the test environment
requirements = ["requirements/dev.txt"]  # which files to install (default: requirements*.txt)
test_args = ["tests.py"]                 # extra pytest arguments
[env]
SERVER_NAME = "localhost"                # environment the tests need
```

### Model (optional)

Providers: **Anthropic** (`ANTHROPIC_API_KEY`, `claude-opus-5-5`), **Groq**
(`GROQ_API_KEY`, optional `GROQ_API_KEY_2` for failover), **Google Gemini**
(`GEMINI_API_KEY`), OpenRouter, Ollama. Default order: anthropic, groq, gemini;
a busy provider hands over after 90 s. Set `FIXLOOP_PROVIDER=groq,gemini` to
choose, and `FIXLOOP_REVIEW_PROVIDER` for a reviewer from a different model. On Gemini's free tier the Pro models
usually report "quota exceeded" and Flash models are sometimes overloaded, so
fixloop retries with backoff, paces requests, and falls through a model list
(pin one with `FIXLOOP_GEMINI_MODEL`). Each run makes at most 6 edit calls.

The model is used for two things only: guarded code edits when no deterministic repair works, and an
adversarial review that can lower — never raise — the verdict. Edits may only
touch source files named in the failure (never manifests, CI, secrets, or test
assertions) and are re-verified like any other change. Without a key both steps
are skipped and reported as skipped.

## Verdicts

| Verdict | Meaning |
|---|---|
| `ready_for_review` | every gate passed, no caveats |
| `needs_attention` | every gate passed; caveats to read (major upgrade, co-upgrades, model-written code, few tests, residual unfixable advisory) |
| `blocked` | a gate failed; accepting needs `--override` and a reason |
| `escalated` | nothing could be fixed and verified; the report says why per finding |
| `baseline_red` | the project's own tests fail before any change, so no fix can be proven; the report says how far the upgrade got and what blocks it |

## How well it works

Measured on real data; full numbers, method and limits in [eval/RESULTS.md](eval/RESULTS.md).

| What | Result |
|---|---|
| Detection vs pip-audit, 11 real requirement files (Airflow, Superset, Redash, Sentry, microblog, ...) | 188/188 vulnerable packages, 0 false positives; 1,052/1,053 advisories (the 1 is a reference false positive) |
| Fix-version choice (checked against OSV) | 183/188 clean; 3 correctly refused (no fixed release exists); 2 leave an advisory that has no fix anywhere, reported as residual |
| Verify gates vs 16 bad and 3 good changes | 16/16 bad blocked, 3/3 good passed |
| Root cause on 9 real failures | 9/9 (small set, partly used during development) |
| End to end, real microblog app | 13/13 vulnerable packages fixed (56 advisories), 2 co-upgrades, tests hold, rescan clean |
| Model-written fixes, 7 hard cases (Groq free tier, every diff read by hand) | correct fixes passed 4/4; after hardening, no wrong fix was presented as acceptable (run 1 let 2 through) |

## Tests

```powershell
.venv\Scripts\python -m pytest
```

```powershell
$env:FIXLOOP_SLOW = "1"; .venv\Scripts\python -m pytest tests\test_integration.py
```

Evaluation scripts: `eval/detect_compare.py`, `eval/gates_eval.py`,
`eval/triage_eval.py`, `eval/e2e.py`.

## Scope today

* Full loop (fix + verify) for **Python** projects (requirements files,
  pyproject). npm and Go manifests are parsed and scanned; their fix/verify
  path is written (Go runs via WSL) but was not exercised in testing here.
* Runs builds and tests on the local machine in isolated virtualenvs, with
  credentials stripped from the environment. It is not a container sandbox:
  only run it on code you would run yourself.
