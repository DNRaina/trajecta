"""Shared hybrid evaluation helpers combining deterministic checks and LLM judges."""
from __future__ import annotations

from typing import Any, Callable

from plugins.base import EvaluationResult

JudgeFn = Callable[[dict[str, Any], str, EvaluationResult, str], dict[str, Any]]


def combine_hybrid(
    det_score: float | None,
    judge_score: float | None,
    weights: dict[str, Any] | None = None,
) -> float | None:
    """Combine deterministic and judge scores with normalized weights."""
    if det_score is None and judge_score is None:
        return None
    if judge_score is None:
        return det_score
    if det_score is None:
        return judge_score
    w = weights or {"deterministic": 0.5, "judge": 0.5}
    w_det = float(w.get("deterministic", 0.5))
    w_judge = float(w.get("judge", 0.5))
    total = w_det + w_judge
    if total <= 0:
        return (det_score + judge_score) / 2.0
    return (w_det * det_score + w_judge * judge_score) / total


def invoke_judge(
    judge_fn: JudgeFn | None,
    task: dict[str, Any],
    output: str,
    det_result: EvaluationResult,
    reason: str,
) -> dict[str, Any] | None:
    """Invoke *judge_fn* if provided and normalize its return shape."""
    if judge_fn is None:
        return None
    res = judge_fn(task, output, det_result, reason)
    score = res.get("score")
    if score is not None:
        score = float(score)
    return {
        "score": score,
        "error": res.get("error"),
        "details": res.get("details", {}),
        "reason": reason,
    }


def format_component_result(
    *,
    evaluator: str,
    mode: str,
    score: float | None,
    passed: bool | None,
    rationale: str,
    deterministic: EvaluationResult,
    judge: dict[str, Any] | None = None,
    needs_judge: bool = False,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Produce a consistent EvaluatorComponent output dictionary."""
    details: dict[str, Any] = {
        "evaluator": evaluator,
        "mode": mode,
        "deterministic": {
            "score": deterministic.score,
            "passed": deterministic.passed,
            "rationale": deterministic.rationale,
            "metadata": deterministic.metadata,
        },
        "needs_judge": needs_judge,
    }
    if judge is not None:
        details["judge"] = judge
    if extra:
        details.update(extra)
    return {
        "score": score,
        "passed": passed,
        "rationale": rationale,
        "metadata": details,
    }
