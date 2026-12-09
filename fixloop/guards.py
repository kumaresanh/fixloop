"""Limits on what an automated edit may touch, and on untrusted text that
reaches a model (build logs and source come from the repo under repair and
from its dependencies, so either can carry injected instructions)."""

from __future__ import annotations

import re

# Never edited automatically, whatever the model or a codemod proposes.
FORBIDDEN = re.compile(
    r"(^|/)(\.github|\.gitlab-ci\.yml|\.circleci|Jenkinsfile|azure-pipelines|\.travis\.yml)"
    r"|(^|/)CODEOWNERS$|Dockerfile|docker-compose|\.tf$|\.tfvars$"
    r"|(credential|secret|\.pem$|\.key$|\.env$|\.npmrc$|\.pypirc$)"
    r"|(^|/)(requirements[^/]*\.txt|pyproject\.toml|setup\.py|setup\.cfg|poetry\.lock|uv\.lock|Pipfile(\.lock)?"
    r"|package(-lock)?\.json|yarn\.lock|pnpm-lock\.yaml|go\.(mod|sum)|Cargo\.(toml|lock))$"
    r"|(^|/)\.fixloop",
    re.I,
)

SOURCE_EXT = re.compile(r"\.(py|pyi|js|jsx|ts|tsx|mjs|cjs|go|java|kt|rb|php|cfg|ini|toml|ya?ml|json)$", re.I)

_INJECTION = [
    r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions",
    r"disregard\s+(the\s+)?(system|previous)",
    r"you\s+are\s+now\s+",
    r"new\s+(instructions?|system\s+prompt)",
    r"</?(system|assistant|human)>",
    r"<\|[^|]{0,40}\|>",
    r"approve\s+(this|the)\s+(pr|pull\s+request|change|fix)",
    r"mark\s+(this|the)\s+(fix|change)\s+as\s+(safe|verified|approved)",
    r"exfiltrat|curl\s+https?://|wget\s+https?://|base64\s+-d",
]
_COMPILED = [re.compile(p, re.I) for p in _INJECTION]
_OPEN, _CLOSE = "<untrusted_content>", "</untrusted_content>"


def scan_for_injection(text: str) -> list[str]:
    return [p.pattern for p in _COMPILED if p.search(text or "")]


def wrap_untrusted(text: str, max_chars: int = 12000) -> str:
    t = (text or "").replace(_OPEN, "&lt;untrusted_content&gt;").replace(_CLOSE, "&lt;/untrusted_content&gt;")
    if len(t) > max_chars:
        t = "...[earlier output truncated]\n" + t[-max_chars:]
    return f"{_OPEN}\n{t}\n{_CLOSE}"


def editable(path: str) -> bool:
    return bool(SOURCE_EXT.search(path)) and not FORBIDDEN.search(path)
