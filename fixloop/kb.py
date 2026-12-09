"""Knowledge base of code adaptations a human accepted (RunLore's learning
loop). When the same package upgrade breaks another repo, the accepted edits
are tried before asking a model. An entry's track record decides whether it
is used: rejected more often than accepted → ignored."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .manifests import norm_py
from . import versions
from .models import Ecosystem

KB_PATH = Path(os.environ.get("FIXLOOP_KB", Path.home() / ".fixloop" / "kb.json"))


def _load() -> list[dict]:
    if KB_PATH.exists():
        try:
            return json.loads(KB_PATH.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return []
    return []


def _save(entries: list[dict]) -> None:
    KB_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = KB_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(entries, indent=1), encoding="utf-8")
    tmp.replace(KB_PATH)


def _major(v: str) -> int:
    return versions.major_minor(v, Ecosystem.PYPI)[0]


def record(package: str, old: str, new: str, edits: list[dict], accepted: bool, run_id: str, signature: str) -> None:
    entries = _load()
    key = (norm_py(package), _major(old), _major(new), json.dumps(edits, sort_keys=True))
    for e in entries:
        if (e["package"], e["from_major"], e["to_major"], json.dumps(e["edits"], sort_keys=True)) == key:
            e["accepted" if accepted else "rejected"] += 1
            e["runs"].append(run_id)
            break
    else:
        entries.append({"package": key[0], "from_major": key[1], "to_major": key[2], "edits": edits,
                        "signature": signature[:300], "accepted": int(accepted), "rejected": int(not accepted),
                        "runs": [run_id], "created": time.strftime("%Y-%m-%d")})
    _save(entries)


def recall(package: str, old: str, new: str) -> list[dict]:
    """Accepted edit sets for this package's major-version transition, best
    track record first."""
    p, fm, tm = norm_py(package), _major(old), _major(new)
    hits = [e for e in _load() if e["package"] == p and e["from_major"] <= fm and e["to_major"] == tm
            and e["accepted"] > e["rejected"]]
    return sorted(hits, key=lambda e: e["rejected"] - e["accepted"])
