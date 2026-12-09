"""Append-only, hash-chained log. Each entry stores the hash of the previous
one, so editing or deleting a past decision breaks the chain and `verify`
reports where."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path


def _h(entry: dict) -> str:
    return hashlib.sha256(json.dumps(entry, sort_keys=True, default=str).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def _last_hash(self) -> str:
        if not self.path.exists():
            return "0" * 64
        last = ""
        with self.path.open(encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    last = line
        return json.loads(last)["hash"] if last else "0" * 64

    def write(self, stage: str, **data) -> dict:
        entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "stage": stage,
                 "data": data, "prev": self._last_hash()}
        entry["hash"] = _h(entry)
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, default=str) + "\n")
        return entry

    def verify(self) -> tuple[bool, str]:
        prev = "0" * 64
        if not self.path.exists():
            return True, "empty"
        for i, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            e = json.loads(line)
            h = e.pop("hash", None)
            if e.get("prev") != prev:
                return False, f"line {i}: chain broken (prev hash mismatch)"
            if _h(e) != h:
                return False, f"line {i}: entry was modified"
            prev = h
        return True, "intact"

    def entries(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(l) for l in self.path.read_text(encoding="utf-8").splitlines() if l.strip()]
