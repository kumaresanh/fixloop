"""Build an isolated environment for a repo snapshot and run its tests,
recording the outcome of every individual test (not just a count) so the
verify stage can say exactly which tests a change broke."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .models import Ecosystem, TestRun

WSL_DISTRO = os.environ.get("FIXLOOP_WSL_DISTRO", "Ubuntu-24.04")


@dataclass
class RepoSpec:
    """How to build and test a repo. Read from .fixloop.toml when present,
    otherwise detected. Every field can be overridden."""
    ecosystem: Ecosystem = Ecosystem.PYPI
    python: str | None = None                       # e.g. "3.11"; None = the running interpreter
    install: list[str] = field(default_factory=list)  # extra pip args lines, e.g. ["-e .[test]"]
    requirements: list[str] = field(default_factory=list)
    test: str = ""                                  # override test command (run inside env)
    test_args: list[str] = field(default_factory=list)
    timeout_s: int = 1200
    env: dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Path, ecosystem: Ecosystem | None = None) -> "RepoSpec":
        spec = cls()
        cfg = root / ".fixloop.toml"
        data = tomllib.loads(cfg.read_text(encoding="utf-8")) if cfg.exists() else {}
        if ecosystem:
            spec.ecosystem = ecosystem
        elif (root / "go.mod").exists() and not _has_python(root):
            spec.ecosystem = Ecosystem.GO
        elif (root / "package.json").exists() and not _has_python(root):
            spec.ecosystem = Ecosystem.NPM
        for k, v in data.items():
            if k == "ecosystem":
                spec.ecosystem = Ecosystem(v)
            elif hasattr(spec, k):
                setattr(spec, k, v)
        if spec.ecosystem == Ecosystem.PYPI and not spec.requirements:
            spec.requirements = _default_requirements(root)
        return spec


def _has_python(root: Path) -> bool:
    return any((root / n).exists() for n in ("pyproject.toml", "setup.py", "setup.cfg", "requirements.txt"))


def _default_requirements(root: Path) -> list[str]:
    """Top-level requirement files, plus a requirements/ dir. Files whose name
    says docs/lint are skipped: they are not needed to run tests and often pin
    tools that do not install on a modern interpreter."""
    found = []
    cands = list(root.glob("requirements*.txt")) + list((root / "requirements").glob("*.txt"))
    for p in sorted(cands):
        n = p.name.lower()
        if any(s in n for s in ("doc", "lint", "typing", "mypy", "release")):
            continue
        found.append(p.relative_to(root).as_posix())
    return found


def _run(cmd: list[str] | str, cwd: Path, timeout: int, env: dict | None = None) -> tuple[int, str, float]:
    start = time.monotonic()
    full_env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PIP_DISABLE_PIP_VERSION_CHECK": "1",
                "NO_COLOR": "1", **(env or {})}
    # Never leak credentials into a build of untrusted code.
    for k in list(full_env):
        if re.search(r"(TOKEN|SECRET|PASSWORD|API_KEY|ACCESS_KEY)", k, re.I):
            full_env.pop(k)
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=timeout, env=full_env,
                           shell=isinstance(cmd, str), text=True, encoding="utf-8", errors="replace")
        return p.returncode, (p.stdout or "") + (p.stderr or ""), time.monotonic() - start
    except subprocess.TimeoutExpired as exc:
        out = (exc.stdout or "") if isinstance(exc.stdout, str) else ""
        return 124, out + f"\n[fixloop] timed out after {timeout}s", time.monotonic() - start
    except FileNotFoundError as exc:
        return 127, f"[fixloop] command not found: {exc}", time.monotonic() - start


def _uv() -> list[str]:
    bundled = os.environ.get("FIXLOOP_UV")          # set by the desktop app (uv.exe shipped alongside)
    if bundled and Path(bundled).exists():
        return [bundled]
    if getattr(sys, "frozen", False):           # packaged app: uv.exe ships inside it
        for base in (Path(getattr(sys, "_MEIPASS", "")), Path(sys.executable).parent):
            if (base / "uv.exe").exists():
                return [str(base / "uv.exe")]
    if shutil.which("uv"):
        return ["uv"]
    return [sys.executable, "-m", "uv"]


_PY_CACHE: dict[str, str] = {}


def _find_python(version: str) -> str:
    """Resolve "3.11" to an interpreter path, installing it with uv if needed.
    Passing an explicit path avoids uv's per-minor-version links, which some
    Windows setups cannot create."""
    if version in _PY_CACHE or Path(version).exists():
        return _PY_CACHE.get(version, version)
    for attempt in range(2):
        code, out, _ = _run([*_uv(), "python", "find", version], Path.cwd(), 120)
        path = out.strip().splitlines()[-1] if code == 0 and out.strip() else ""
        if path and Path(path).exists():
            _PY_CACHE[version] = path
            return path
        if attempt == 0:
            _run([*_uv(), "python", "install", version], Path.cwd(), 900)
    return version


def _env_python(envdir: Path) -> Path:
    return envdir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


class Runner:
    def __init__(self, spec: RepoSpec, workroot: Path):
        self.spec = spec
        self.workroot = workroot

    def run(self, repo: Path, label: str) -> TestRun:
        if self.spec.ecosystem == Ecosystem.PYPI:
            return self._python(repo, label)
        if self.spec.ecosystem == Ecosystem.GO:
            return self._go(repo, label)
        return TestRun(ok=False, ran=False, note=f"no runner for {self.spec.ecosystem.value} "
                       "in this environment (node/npm not installed)")

    # ------------------------------------------------------------ python --
    def _python(self, repo: Path, label: str) -> TestRun:
        envdir = self.workroot / f"env-{label}"
        if envdir.exists():
            shutil.rmtree(envdir, ignore_errors=True)
        log: list[str] = []
        venv_cmd = [*_uv(), "venv", str(envdir), "--seed", "-q"]
        if self.spec.python:
            venv_cmd += ["--python", _find_python(self.spec.python)]
        code, out, _ = _run(venv_cmd, repo, 600)
        log.append(out)
        if code != 0:
            return TestRun(ok=False, ran=False, output_tail=out[-4000:], note="could not create environment")
        py = str(_env_python(envdir))
        args: list[str] = []
        for r in self.spec.requirements:
            if (repo / r).exists():
                args += ["-r", r]
        for line in self.spec.install:
            args += line.split()
        if not self.spec.install and ((repo / "setup.py").exists() or (repo / "pyproject.toml").exists()
                                      and _pyproject_is_package(repo / "pyproject.toml")):
            args += ["-e", "."]
        args += ["pytest"]
        start = time.monotonic()
        code, out, _ = _run([*_uv(), "pip", "install", "--python", py, "-q", *args], repo,
                            self.spec.timeout_s, self.spec.env)
        log.append(out)
        if code != 0:
            return TestRun(ok=False, ran=False, output_tail=_tail(out), duration_s=time.monotonic() - start,
                           command="uv pip install " + " ".join(args),
                           note="dependency install/resolution failed")
        junit = self.workroot / f"junit-{label}.xml"
        junit.unlink(missing_ok=True)
        if self.spec.test:
            cmd = self.spec.test.replace("{python}", f'"{py}"').replace("{junit}", f'"{junit}"')
        else:
            cmd = [py, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "junit_family=xunit2",
                   f"--junitxml={junit}", "-W", "ignore::DeprecationWarning", *self.spec.test_args]
        code, out, dur = _run(cmd, repo, self.spec.timeout_s, self.spec.env)
        run = parse_junit(junit) if junit.exists() else TestRun(ok=False, ran=False)
        run.env_ok = True
        run.ok = code == 0
        run.ran = junit.exists() and code in (0, 1)   # 0 pass, 1 test failures; 2-5 = pytest itself failed
        if code == 5:   # no tests collected
            run.ran, run.note = True, "no tests collected"
        if not run.ran and not run.note:
            run.note = f"test runner exited {code} without results"
        run.output_tail, run.duration_s = _tail(out), dur
        run.command = cmd if isinstance(cmd, str) else " ".join(map(str, cmd))
        return run

    def resolve(self, repo: Path) -> tuple[bool | None, str]:
        """Dry-run dependency resolution (no install, no tests): seconds instead
        of minutes, so resolver conflicts are cleared before a test cycle is
        spent. Returns (resolvable, output); None if it cannot be checked."""
        if self.spec.ecosystem != Ecosystem.PYPI:
            return None, "resolution check only for Python"
        reqs = [r for r in self.spec.requirements if (repo / r).exists()]
        if not reqs:
            return None, "no requirement files to resolve"
        base_py = _env_python(self.workroot / "env-baseline")
        py = str(base_py) if base_py.exists() else (_find_python(self.spec.python) if self.spec.python else sys.executable)
        code, out, _ = _run([*_uv(), "pip", "compile", *reqs, "--python", py, "-q", "--no-header",
                             "--no-annotate", "-o", os.devnull], repo, 300)
        return code == 0, out

    def installed(self, label: str) -> list[tuple[str, str]] | None:
        """Exact packages in the env built for `label` (Python only): what is
        actually installed, transitive dependencies included. None if unknown."""
        if self.spec.ecosystem != Ecosystem.PYPI:
            return None
        py = _env_python(self.workroot / f"env-{label}")
        if not py.exists():
            return None
        code, out, _ = _run([*_uv(), "pip", "freeze", "--python", str(py)], self.workroot, 120)
        if code != 0:
            return None
        pkgs = []
        for line in out.splitlines():
            if "==" in line and not line.startswith(("-e", "#")):
                n, _, v = line.partition("==")
                pkgs.append((n.strip(), v.strip()))
        return pkgs

    # ---------------------------------------------------------------- go --
    def _go(self, repo: Path, label: str) -> TestRun:
        def go(args: str) -> tuple[int, str, float]:
            if shutil.which("go"):
                return _run(f"go {args}", repo, self.spec.timeout_s, self.spec.env)
            wsl_path = "/mnt/" + str(repo.resolve()).replace(":", "").replace("\\", "/")
            wsl_path = wsl_path[:5] + wsl_path[5].lower() + wsl_path[6:]
            return _run(["wsl", "-d", WSL_DISTRO, "--", "bash", "-lc",
                         f"cd '{wsl_path}' && GOFLAGS=-mod=mod go {args}"], repo, self.spec.timeout_s)
        code, out, _ = go("mod tidy")
        if code != 0:
            return TestRun(ok=False, ran=False, output_tail=_tail(out), note="go mod tidy failed")
        code, out, _ = go("build ./...")
        if code != 0:
            return TestRun(ok=False, ran=False, output_tail=_tail(out), note="go build failed")
        code, out, dur = go("test -json -count=1 ./...")
        run = parse_go_json(out)
        run.env_ok = True
        run.ok, run.ran, run.duration_s = code == 0, bool(run.total) or code == 0, dur
        run.output_tail, run.command = _tail(out), "go test -json ./..."
        return run


def _pyproject_is_package(p: Path) -> bool:
    try:
        d = tomllib.loads(p.read_text(encoding="utf-8"))
    except tomllib.TOMLDecodeError:
        return False
    return "build-system" in d or "project" in d or "poetry" in d.get("tool", {})


def _tail(s: str, n: int = 6000) -> str:
    return s[-n:]


def parse_junit(path: Path) -> TestRun:
    from xml.etree.ElementTree import ParseError
    run = TestRun(ok=False, ran=True)
    try:
        root = _safe_parse(path)
    except (ParseError, OSError):
        return TestRun(ok=False, ran=False, note="unreadable junit report")
    for tc in root.iter("testcase"):
        tid = f"{tc.get('classname', '')}::{tc.get('name', '')}"
        kinds = {child.tag for child in tc}
        if "skipped" in kinds:
            run.skipped.add(tid)
        elif "error" in kinds:
            run.errors.add(tid)
        elif "failure" in kinds:
            run.failed.add(tid)
        else:
            run.passed.add(tid)
        for child in tc:
            if child.tag in ("failure", "error"):
                text = (child.get("message") or "") + "\n" + (child.text or "")
                run.messages[tid] = text[-8000:]
    return run


def _safe_parse(path: Path):
    """Parse junit XML without entity expansion (the file is written by code
    under test, so treat it as untrusted)."""
    import xml.etree.ElementTree as ET
    data = path.read_bytes()
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise ET.ParseError("DTD not allowed in junit report")
    return ET.fromstring(data)


def parse_go_json(out: str) -> TestRun:
    run = TestRun(ok=False, ran=True)
    for line in out.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict) or not ev.get("Test"):
            continue
        tid = f"{ev.get('Package')}::{ev['Test']}"
        act = ev.get("Action")
        if act == "pass":
            run.passed.add(tid)
        elif act == "fail":
            run.failed.add(tid)
        elif act == "skip":
            run.skipped.add(tid)
    return run
