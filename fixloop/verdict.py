"""APPROVE: turn gate results into the recommendation a person sees.

PR-Agent's rule, kept exactly: the verdict comes from facts the pipeline
checked. A gate that could not be evaluated counts as failed. A model's
review may lower the verdict, never raise it.
"""

from __future__ import annotations

from .models import Gate, Verdict


def compute(gates: list[Gate], review: dict | None, caveats: list[str]) -> tuple[Verdict, list[str]]:
    reasons: list[str] = []
    failed_blocking = [g for g in gates if g.blocking and not g.passed]
    if failed_blocking:
        return Verdict.BLOCKED, [f"{g.name}: {g.detail}" for g in failed_blocking]
    verdict = Verdict.READY
    soft = [g for g in gates if not g.blocking and not g.passed]
    if soft or caveats:
        verdict = Verdict.ATTENTION
        reasons += [f"{g.name}: {g.detail}" for g in soft] + caveats
    if review:
        rec = review.get("recommendation")
        concerns = [f"reviewer ({rec}): {c}" for c in review.get("concerns", [])] or [f"reviewer: {rec}"]
        if rec == "reject":
            # Live testing: "reject" fell only on a fix tailored to the tests
            # (url_fix -> replace(' ', '%20')). Blocking is still a downgrade;
            # a person can override it with a reason.
            return Verdict.BLOCKED, concerns + reasons
        if rec == "needs_review":
            verdict = Verdict.ATTENTION   # a downgrade only; it cannot unblock anything
            reasons += concerns
    return verdict, reasons
