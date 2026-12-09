"""Anchored search/replace edits (the Aurora approach, itself ported from
opencode/cline). A model is much more reliable at quoting the lines it wants
to change than at producing a unified diff with correct line numbers.

The replacer chain goes from strict to lenient, and every strategy must find
exactly ONE match unless replace_all is set: an ambiguous anchor is an error,
never a guess.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .guards import editable


@dataclass
class Edit:
    path: str
    old: str
    new: str
    replace_all: bool = False


class EditError(RuntimeError):
    pass


def _exact(content: str, old: str):
    start = 0
    while (i := content.find(old, start)) != -1:
        yield i, i + len(old)
        start = i + 1


def _line_spans(content: str) -> list[tuple[int, int, str]]:
    spans, pos = [], 0
    for line in content.splitlines(keepends=True):
        spans.append((pos, pos + len(line), line))
        pos += len(line)
    return spans


def _by_lines(content: str, old: str, norm):
    want = [norm(l) for l in old.strip("\n").splitlines()]
    if not want or not any(want):
        return
    spans = _line_spans(content)
    for i in range(len(spans) - len(want) + 1):
        window = spans[i:i + len(want)]
        if all(norm(w[2].rstrip("\r\n")) == x for w, x in zip(window, want)):
            end = window[-1][1]
            # do not swallow the final newline of the block
            if content[window[-1][0]:end].endswith("\n") and not old.endswith("\n"):
                end -= 2 if content[window[-1][0]:end].endswith("\r\n") else 1
            yield window[0][0], end


def _trimmed(content, old):
    return _by_lines(content, old, lambda s: s.strip())


def _ws(content, old):
    return _by_lines(content, old, lambda s: re.sub(r"\s+", " ", s).strip())


STRATEGIES = [("exact", _exact), ("line_trimmed", _trimmed), ("whitespace", _ws)]


def _reindent(new: str, matched: str, old: str) -> str:
    """When the match was found ignoring indentation, shift `new` by the same
    amount the file's block is indented relative to `old`."""
    def indent(s: str) -> str:
        first = next((l for l in s.splitlines() if l.strip()), "")
        return first[: len(first) - len(first.lstrip())]
    have, had = indent(matched), indent(old)
    if have == had:
        return new
    out = []
    for l in new.splitlines(keepends=True):
        if l.strip() and l.startswith(had):
            l = have + l[len(had):]
        elif l.strip() and not had:
            l = have + l
        out.append(l)
    return "".join(out)


def apply_to_text(content: str, e: Edit) -> tuple[str, str]:
    if e.old == e.new:
        raise EditError("old and new text are identical")
    if not e.old.strip():
        raise EditError("empty anchor")
    for name, strat in STRATEGIES:
        matches = list(strat(content, e.old))
        if not matches:
            continue
        if len(matches) > 1 and not e.replace_all:
            raise EditError(f"anchor matches {len(matches)} places ({name}); add more context")
        out, last = [], 0
        for s, t in matches:
            if s < last:
                continue
            new = e.new if name == "exact" else _reindent(e.new, content[s:t], e.old)
            out.append(content[last:s])
            out.append(new)
            last = t
        out.append(content[last:])
        return "".join(out), name
    raise EditError("anchor text not found in file")


def apply_edits(root: Path, edits: list[Edit], allowed: set[str] | None) -> list[str]:
    """Apply all edits or none. `allowed` limits which files may change
    (None = any editable source file)."""
    staged: dict[str, str] = {}
    for e in edits:
        rel = e.path.replace("\\", "/")
        while rel.startswith("./"):
            rel = rel[2:]
        p = (root / rel).resolve()
        if root.resolve() not in p.parents:
            raise EditError(f"{e.path}: outside the repository")
        rel = p.relative_to(root.resolve()).as_posix()
        if not editable(rel):
            raise EditError(f"{rel}: not an editable source file (manifests, CI, secrets are off limits)")
        if allowed is not None and rel not in allowed:
            raise EditError(f"{rel}: not among the files named in the failure {sorted(allowed)}")
        if not p.exists():
            raise EditError(f"{rel}: file does not exist")
        # bytes→str keeps CRLF intact; read_text would normalise line endings
        current = staged.get(rel) or p.read_bytes().decode("utf-8", errors="replace")
        staged[rel], _ = apply_to_text(current, e)
    for rel, text in staged.items():
        (root / rel).write_text(text, encoding="utf-8", newline="")
    return sorted(staged)
