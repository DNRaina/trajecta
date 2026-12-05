"""Math evaluator component: exact numeric verification with optional LLM reasoning judgement."""
from __future__ import annotations

from typing import Any

from plugins.exact_text import ExactTextEvaluator
from plugins.math_numeric import MathNumericEvaluator

from .hybrid import JudgeFn, combine_hybrid, format_component_result, invoke_judge
from .protocol import EvaluatorComponent


class MathEvaluatorComponent(EvaluatorComponent):
    """Checks exact numeric answers and feeds reasoning to an LLM judge when needed."""

    def __init__(
        self,
        judge_fn: JudgeFn | None = None,
        policy: str = "if_needed",
        hybrid_weights: dict[str, Any] | None = None,
    ) -> None:
        self._numeric = MathNumericEvaluator()
        self._exact_io = ExactTextEvaluator()
        self._judge_fn = judge_fn
        self._policy = policy
        self._weights = hybrid_weights

    def evaluate(self, task: dict, output: str) -> dict:
        meta = task.get("metadata") or {}
        if meta.get("require_exact_io"):
            det = self._exact_io.evaluate(task, output)
            return format_component_result(
                evaluator=self._exact_io.identifier,
                mode="exact_io",
                score=det.score,
                passed=det.passed,
                rationale=det.rationale,
                deterministic=det,
                needs_judge=False,
            )

        det = self._numeric.evaluate(task, output)
        reasoning_present = bool(det.metadata.get("reasoning_present"))
        force_judge = bool(meta.get("judge_reasoning"))

        if self._policy == "never":
            should_judge = False
        elif self._policy == "always":
            should_judge = True
        else:  # "if_needed"
            should_judge = (det.passed is not True) or force_judge

        judge_res = None
        if should_judge and self._judge_fn is not None:
            reason = "math_reasoning_verification" if det.passed else "math_answer_mismatch_or_unparseable"
            judge_res = invoke_judge(self._judge_fn, task, output, det, reason)

        judge_score = None if judge_res is None else judge_res.get("score")
        if judge_score is not None:
            final_score = det.score if det.passed else combine_hybrid(det.score, judge_score, self._weights)
            rationale = f"{det.rationale}; reasoning evaluated by LLM judge"
        else:
            final_score = det.score
            rationale = det.rationale

        needs_judge = bool(should_judge and judge_res is None)
        return format_component_result(
            evaluator=self._numeric.identifier,
            mode="math_hybrid",
            score=final_score,
            passed=det.passed,
            rationale=rationale,
            deterministic=det,
            judge=judge_res,
            needs_judge=needs_judge,
            extra={"reasoning_present": reasoning_present},
        )
