# FixLoop desktop app

Find vulnerable dependencies in a project, fix them, prove the fix works, and
decide — with buttons, no terminal.

## Install

1. Install **Git** if you don't have it: <https://git-scm.com/download/win>
   (default options are fine).
2. Copy the `FixLoop` folder anywhere (for example `C:\Program Files\FixLoop`
   or your Documents) and double-click **FixLoop.exe**.
3. Optional: **Help → Add desktop shortcut**.

Python does not need to be installed: FixLoop downloads the interpreter a
project needs the first time (internet connection required).

## Use

1. **Project to check** — click **Folder…**, click **.zip…**, or drag the
   project onto the window.
2. **Options** (all optional)
   * *Only fix* — e.g. `werkzeug, flask`; empty means every vulnerable package.
   * *Python version* — leave on Automatic unless the project needs a specific one.
   * *Requirement files* — e.g. `requirements/dev.txt` if the project keeps them in a folder.
   * *Let AI write code fixes* — used only when an upgrade breaks code and no
     built-in fix applies. Needs a key (**Settings → AI keys**).
   * *Save results in* — where each run's report and evidence are kept.
3. **Your name** — recorded with your decision.
4. Click **Find and fix** (or **Quick scan** to only list problems, changing nothing).

While it runs, the **Live console** shows every step and the bar at the top
lights up: Find → Fix → Verify → Approve. **Stop** ends a run at any time.

## Read the result

| Banner | Meaning |
|---|---|
| READY FOR REVIEW | every check passed |
| NEEDS ATTENTION | every check passed; read the caveats (major upgrades, few tests, AI-written code) |
| BLOCKED | a check failed; you can still accept, but only with a reason |
| ESCALATED | nothing could be fixed and proven; the report says why for each package |
| BASELINE FAILING | the project's own tests fail before any change, so nothing can be proven |

Tabs: **Results** (packages and every proof check), **Full report**,
**Changes** (exact lines added and removed).

## Decide

* **Accept the fix** — for a Git project, FixLoop creates a branch
  `fixloop/<run>` with the change; your current files are not touched. For a
  folder or .zip, use **Save fixed copy…** to get the fixed project.
* **Reject** — records why.

Every decision is written to a tamper-evident audit log in the results folder.
Nothing in your project changes until you accept.

## AI keys

**Settings → AI keys** saves keys in your Windows user settings (this computer
only). Saved keys are never displayed. Free options: Groq
(<https://console.groq.com/keys>) and Gemini
(<https://aistudio.google.com/app/apikey>). With *Groq, then Gemini if busy*,
FixLoop asks Groq first and switches to Gemini after 90 seconds.

## Good to know

* FixLoop runs the project's tests on your computer, in isolated environments,
  with your keys and tokens removed from what they can see. Only check projects
  you would run yourself.
* Python projects are fully supported (find, fix and prove). npm and Go
  projects are scanned; fixing them is not yet tested.
