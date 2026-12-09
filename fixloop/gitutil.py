from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from .manifests import SKIP_DIRS

_ID = ["-c", "user.name=fixloop", "-c", "user.email=fixloop@localhost", "-c", "commit.gpgsign=false",
       "-c", "core.autocrlf=false", "-c", "core.safecrlf=false"]


def git(cwd: Path, *args: str, check: bool = True, timeout: int = 300) -> str:
    # bytes in, decoded by hand: text mode would turn CRLF into LF and a diff
    # of a CRLF file would no longer apply
    p = subprocess.run(["git", *_ID, *args], cwd=cwd, capture_output=True, timeout=timeout)
    out = p.stdout.decode("utf-8", errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {p.stderr.decode('utf-8', 'replace').strip()[:500]}")
    return out


def write_patch(path: Path, diff: str) -> Path:
    """Write a patch byte-exact (no newline translation on Windows)."""
    path.write_bytes(diff.encode("utf-8"))
    return path


def is_repo(path: Path) -> bool:
    try:
        return git(path, "rev-parse", "--show-toplevel", check=True).strip() != ""
    except (RuntimeError, OSError):
        return False


def snapshot(src: Path, dst: Path) -> str:
    """Copy the repo's working tree (including uncommitted edits — that is
    what the person is looking at) into dst and commit it as the baseline.
    Returns the baseline commit id."""
    def ignore(dirpath, names):
        return [n for n in names if n in SKIP_DIRS]
    shutil.copytree(src, dst, ignore=ignore, symlinks=True)
    git(dst, "init", "-q")
    git(dst, "add", "-A")
    git(dst, "commit", "-q", "--allow-empty", "--no-verify", "-m", "fixloop baseline")
    return git(dst, "rev-parse", "HEAD").strip()


def reset(repo: Path, rev: str) -> None:
    git(repo, "checkout", "-q", rev, "--", ".")
    git(repo, "clean", "-fdq")


def diff(repo: Path, rev: str) -> str:
    return git(repo, "diff", "--no-color", "--no-ext-diff", rev)


def changed_files(repo: Path, rev: str) -> list[str]:
    return [l for l in git(repo, "diff", "--name-only", rev).splitlines() if l]
