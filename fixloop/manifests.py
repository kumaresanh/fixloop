"""Read dependencies from manifests/lockfiles, and bump a pin in place.

Parsing is deliberately conservative: a version is only reported as pinned
when the file states it exactly. A range like `flask>=2` tells us nothing
about what is installed, so it is reported unpinned and never scanned as if
it were a specific version (that is how scanners produce false positives).
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from .models import Dependency, Ecosystem

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build",
             ".tox", ".nox", "vendor", "site-packages", ".fixloop", ".mypy_cache"}

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*(.*)$")
_PIN = re.compile(r"^===?\s*([A-Za-z0-9.!+_*-]+)\s*$")


def norm_py(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _iter_files(root: Path):
    for p in root.rglob("*"):
        if p.is_file() and not (set(p.relative_to(root).parts[:-1]) & SKIP_DIRS):
            yield p


def _is_requirements(p: Path) -> bool:
    n = p.name.lower()
    return n.endswith(".txt") and ("requirements" in n or p.parent.name.lower() == "requirements")


def _split_spec(rest: str) -> tuple[str, str]:
    """Return (specifier, marker) from the text after the package name."""
    spec, _, marker = rest.partition(";")
    return spec.strip(), marker.strip()


def parse_requirement_line(line: str) -> tuple[str, str, str] | None:
    """(name, spec, version_if_pinned) or None for non-requirement lines."""
    line = line.split(" #", 1)[0].split("\t#", 1)[0].strip()
    if not line or line.startswith(("#", "-", "git+", "http:", "https:", "file:", ".")):
        return None
    line = re.sub(r"\s--hash[= ]\S+", "", line).rstrip("\\").strip()
    m = _REQ_NAME.match(line)
    if not m:
        return None
    name, _extras, rest = m.groups()
    if rest.startswith("@"):
        return None  # direct URL reference
    spec, _marker = _split_spec(rest)
    spec = spec.replace(" ", "")
    pin = _PIN.match(spec)
    version = pin.group(1) if pin and "*" not in pin.group(1) else ""
    return name, spec, version


def parse_requirements(path: Path, rel: str) -> list[Dependency]:
    deps = []
    for i, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        r = parse_requirement_line(raw)
        if r:
            name, spec, version = r
            deps.append(Dependency(name, version, Ecosystem.PYPI, rel, True, bool(version), i, spec))
    return deps


def _pep508(s: str) -> tuple[str, str, str] | None:
    return parse_requirement_line(s)


def parse_pyproject(path: Path, rel: str) -> list[Dependency]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except tomllib.TOMLDecodeError:
        return []
    out: list[Dependency] = []
    text_lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    def line_of(name: str) -> int | None:
        pat = re.compile(rf"[\"']?{re.escape(name)}[\"'\[\s=<>~!]", re.I)
        for i, l in enumerate(text_lines, 1):
            if pat.search(l):
                return i
        return None

    proj = data.get("project", {})
    groups = [proj.get("dependencies", [])] + list(proj.get("optional-dependencies", {}).values())
    groups += list(data.get("dependency-groups", {}).values())
    for group in groups:
        for s in group:
            if not isinstance(s, str):
                continue
            r = _pep508(s)
            if r:
                n, spec, v = r
                out.append(Dependency(n, v, Ecosystem.PYPI, rel, True, bool(v), line_of(n), spec))
    poetry = data.get("tool", {}).get("poetry", {})
    tables = [poetry.get("dependencies", {}), poetry.get("dev-dependencies", {})]
    tables += [g.get("dependencies", {}) for g in poetry.get("group", {}).values()]
    for table in tables:
        for n, v in table.items():
            if n.lower() == "python":
                continue
            spec = v if isinstance(v, str) else (v.get("version", "") if isinstance(v, dict) else "")
            exact = re.fullmatch(r"=?=?\s*(\d[\w.+!-]*)", spec.strip()) if spec else None
            out.append(Dependency(n, exact.group(1) if exact else "", Ecosystem.PYPI, rel, True,
                                  bool(exact), line_of(n), spec))
    return out


def parse_poetry_lock(path: Path, rel: str) -> list[Dependency]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except tomllib.TOMLDecodeError:
        return []
    return [Dependency(p["name"], p["version"], Ecosystem.PYPI, rel, False, True)
            for p in data.get("package", []) if "name" in p and "version" in p]


def parse_uv_lock(path: Path, rel: str) -> list[Dependency]:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8", errors="replace"))
    except tomllib.TOMLDecodeError:
        return []
    out = []
    for p in data.get("package", []):
        src = p.get("source", {})
        if "name" in p and "version" in p and not ({"editable", "virtual", "directory"} & set(src)):
            out.append(Dependency(p["name"], p["version"], Ecosystem.PYPI, rel, False, True))
    return out


def parse_pipfile_lock(path: Path, rel: str) -> list[Dependency]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return []
    out = []
    for section in ("default", "develop"):
        for n, meta in (data.get(section) or {}).items():
            v = str(meta.get("version", "")).lstrip("=") if isinstance(meta, dict) else ""
            if v:
                out.append(Dependency(n, v, Ecosystem.PYPI, rel, False, True))
    return out


def parse_package_json(path: Path, rel: str) -> list[Dependency]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return []
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    out = []
    for section in ("dependencies", "devDependencies", "optionalDependencies"):
        for n, spec in (data.get(section) or {}).items():
            if not isinstance(spec, str):
                continue
            exact = re.fullmatch(r"=?v?(\d+\.\d+\.\d+(?:-[\w.]+)?)", spec.strip())
            ln = next((i for i, l in enumerate(lines, 1) if f'"{n}"' in l), None)
            out.append(Dependency(n, exact.group(1) if exact else "", Ecosystem.NPM, rel, True,
                                  bool(exact), ln, spec))
    return out


def parse_package_lock(path: Path, rel: str) -> list[Dependency]:
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return []
    out, seen = [], set()
    pkgs = data.get("packages")
    if isinstance(pkgs, dict):  # lockfile v2/v3
        for loc, meta in pkgs.items():
            if not loc or not isinstance(meta, dict) or meta.get("link"):
                continue
            name = meta.get("name") or loc.split("node_modules/")[-1]
            v = meta.get("version")
            if v and (name, v) not in seen:
                seen.add((name, v))
                direct = loc.count("node_modules/") == 1
                out.append(Dependency(name, v, Ecosystem.NPM, rel, direct, True))
        return out

    def walk(deps: dict, depth: int):  # lockfile v1
        for name, meta in (deps or {}).items():
            v = meta.get("version")
            if v and (name, v) not in seen:
                seen.add((name, v))
                out.append(Dependency(name, v, Ecosystem.NPM, rel, depth == 0, True))
            walk(meta.get("dependencies", {}), depth + 1)
    walk(data.get("dependencies", {}), 0)
    return out


_GOREQ = re.compile(r"^\s*(?:require\s+)?([\w.\-/~]+\.[\w.\-/~]+)\s+(v[\w.\-+]+)(\s*//\s*indirect)?\s*$")


def parse_go_mod(path: Path, rel: str) -> list[Dependency]:
    out, in_block = [], False
    for i, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if line.startswith("require ("):
            in_block = True
            continue
        if in_block and line == ")":
            in_block = False
            continue
        if in_block or line.startswith("require "):
            m = _GOREQ.match(line)
            if m:
                out.append(Dependency(m.group(1), m.group(2), Ecosystem.GO, rel,
                                      not m.group(3), True, i, m.group(2)))
    return out


PARSERS = [
    (lambda p: _is_requirements(p), parse_requirements),
    (lambda p: p.name == "pyproject.toml", parse_pyproject),
    (lambda p: p.name == "poetry.lock", parse_poetry_lock),
    (lambda p: p.name == "uv.lock", parse_uv_lock),
    (lambda p: p.name == "Pipfile.lock", parse_pipfile_lock),
    (lambda p: p.name == "package.json", parse_package_json),
    (lambda p: p.name == "package-lock.json", parse_package_lock),
    (lambda p: p.name == "go.mod", parse_go_mod),
]


def discover(root: Path) -> list[Dependency]:
    root = Path(root)
    deps: list[Dependency] = []
    for p in sorted(_iter_files(root)):
        for match, parse in PARSERS:
            if match(p):
                deps.extend(parse(p, p.relative_to(root).as_posix()))
                break
    return deps


# ---------------------------------------------------------------- bumping ---

class BumpError(RuntimeError):
    pass


def bump(root: Path, dep: Dependency, new_version: str) -> list[str]:
    """Edit the declaring file(s) so `dep` resolves to `new_version`.

    Returns the repo-relative files changed. Lockfiles are not hand-edited
    (OpenHands lesson: regenerate them with the tool), except go.mod which IS
    the declaration. Every file that pins the same package gets the same
    version, otherwise two requirement files disagree and pip picks one.
    """
    root = Path(root)
    changed: list[str] = []
    eco = dep.ecosystem
    for p in sorted(_iter_files(root)):
        rel = p.relative_to(root).as_posix()
        text = p.read_bytes().decode("utf-8", errors="replace")   # keep CRLF as-is
        new = None
        if eco == Ecosystem.PYPI and _is_requirements(p):
            new = _bump_requirements(text, dep.name, new_version)
        elif eco == Ecosystem.PYPI and p.name == "pyproject.toml":
            new = _bump_pyproject(text, dep.name, new_version)
        elif eco == Ecosystem.NPM and p.name == "package.json":
            new = _bump_package_json(text, dep.name, new_version)
        elif eco == Ecosystem.GO and p.name == "go.mod":
            new = _bump_go_mod(text, dep.name, new_version)
        if new is not None and new != text:
            p.write_text(new, encoding="utf-8", newline="")
            changed.append(rel)
    if not changed:
        raise BumpError(f"no pinned declaration of {dep.name} found to bump "
                        f"(declared in {dep.manifest}; transitive or range-only)")
    return changed


def _bump_requirements(text: str, name: str, version: str) -> str | None:
    out, changed = [], False
    for line in text.splitlines(keepends=True):
        r = parse_requirement_line(line)
        if r and norm_py(r[0]) == norm_py(name) and r[2]:
            # Replace only the version token after == / ===; keep extras, markers,
            # comments and line endings exactly as they were.
            new_line = re.sub(r"(===?\s*)[A-Za-z0-9.!+_-]+", lambda m: m.group(1) + version, line, count=1)
            # Hashes pin the old artifact and would make pip refuse the new one.
            if "--hash" in new_line:
                new_line = re.sub(r"\s*--hash[= ]\S+", "", new_line)
            changed |= new_line != line
            out.append(new_line)
        else:
            out.append(line)
    return "".join(out) if changed else None


def _bump_pyproject(text: str, name: str, version: str) -> str | None:
    n = r"[-_.]+".join(re.escape(part) for part in re.split(r"[-_.]+", name))
    # PEP 621 strings: "name==1.2.3" or "name[extra]==1.2.3 ; marker"
    pat = re.compile(rf"([\"'](?i:{n})\s*(?:\[[^\]]*\])?\s*===?\s*)([A-Za-z0-9.!+_-]+)")
    new, k = pat.subn(lambda m: m.group(1) + version, text)
    # Poetry tables: name = "1.2.3" / "==1.2.3" / {version = "1.2.3"}
    pat2 = re.compile(rf"(^\s*[\"']?(?i:{n})[\"']?\s*=\s*(?:\{{[^}}]*version\s*=\s*)?[\"']=?=?)(\d[\w.+!-]*)([\"'])", re.M)
    new, k2 = pat2.subn(lambda m: m.group(1) + version + m.group(3), new)
    return new if k + k2 else None


def _bump_package_json(text: str, name: str, version: str) -> str | None:
    pat = re.compile(rf'("{re.escape(name)}"\s*:\s*")([~^=]?)v?\d+\.\d+\.\d+[\w.\-+]*(")')
    new, k = pat.subn(lambda m: m.group(1) + m.group(2) + version + m.group(3), text)
    return new if k else None


def _bump_go_mod(text: str, name: str, version: str) -> str | None:
    pat = re.compile(rf"(^\s*(?:require\s+)?{re.escape(name)}\s+)v[\w.\-+]+", re.M)
    v = version if version.startswith("v") else "v" + version
    new, k = pat.subn(lambda m: m.group(1) + v, text)
    return new if k else None
