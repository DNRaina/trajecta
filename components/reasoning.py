"""Reasoning & hybrid evaluator components for objective and general tasks."""
from __future__ import annotations

import re
from typing import Any

from plugins.bbh import BBHExactEvaluator
from plugins.exact_text import ExactTextEvaluator

from .hybrid import JudgeFn, combine_hybrid, format_component_result, invoke_judge
from .protocol import EvaluatorComponent

_CONCLUSION_RE = re.compile(
    r"(?:final\s+answer\s*[:\-]|therefore[,\s]+(?:the\s+)?answer\s+is|answer\s+is)\s*([^\n.]+)",
    re.IGNORECASE,
)


def _analyze_reasoning(output: str, expected: str) -> dict[str, Any]:
    """Extract candidate conclusion and reasoning presence for objective tasks."""
    normalized_expected = re.sub(r"\s+", " ", expected.strip().casefold())
    match = None
    for candidate in _CONCLUSION_RE.finditer(output):
        match = candidate.group(1).strip()
    extracted_norm = re.sub(r"\s+", " ", match.casefold()) if match else None
    has_reasoning = len(output.strip().splitlines()) > 1 or len(output.split()) > max(3, len(expected.split()) + 2)
    return {
        "reasoning_present": has_reasoning,
        "extracted_conclusion": match,
        "extracted_matches_expected": (extracted_norm == normalized_expected) if extracted_norm is not None else False,
    }


class ObjectiveEvaluatorComponent(EvaluatorComponent):
    """Objective tasks: deterministic exact match combined with reasoning logic & LLM judge."""

    def __init__(
        self,
        judge_fn: JudgeFn | None = None,
        policy: str = "when_available",
        hybrid_weights: dict[str, Any] | None = None,
    ) -> None:
        self._bbh = BBHExactEvaluator()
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

        det = self._bbh.evaluate(task, output)
        reasoning_info = _analyze_reasoning(output, task.get("reference_answer", ""))

        # Objective deterministic score: exact match, or partial credit if conclusion matches inside reasoning
        det_score = det.score
        if not det.passed and reasoning_info["extracted_matches_expected"]:
            det_score = 0.75

        judge_res = None
        should_judge = self._policy != "never"
        if should_judge and self._judge_fn is not None:
            judge_res = invoke_judge(self._judge_fn, task, output, det, "objective_exact_and_reasoning")

        judge_score = None if judge_res is None else judge_res.get("score")
        final_score = combine_hybrid(det_score, judge_score, self._weights)
        passed = det.passed if judge_score is None else (final_score is not None and final_score >= 0.5)
        rationale = det.rationale
        if reasoning_info["extracted_matches_expected"] and not det.passed:
            rationale += "; extracted conclusion matches expected"
        if judge_res is not None:
            rationale += "; reasoning verified by LLM judge"

        return format_component_result(
            evaluator=self._bbh.identifier,
            mode="objective_hybrid",
            score=final_score,
            passed=passed,
            rationale=rationale,
            deterministic=det,
            judge=judge_res,
            needs_judge=(should_judge and judge_res is None),
            extra={"reasoning_analysis": reasoning_info},
        )


class HybridEvaluatorComponent(EvaluatorComponent):
    """General tasks: hybrid deterministic baseline + LLM judge (unless exact I/O required)."""

    def __init__(
        self,
        judge_fn: JudgeFn | None = None,
        policy: str = "when_available",
        hybrid_weights: dict[str, Any] | None = None,
        deterministic_evaluator: str = "bbh_exact",
    ) -> None:
        self._det = ExactTextEvaluator() if deterministic_evaluator == "exact_text" else BBHExactEvaluator()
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

        det = self._det.evaluate(task, output)
        should_judge = self._policy != "never"
        judge_res = None
        if should_judge and self._judge_fn is not None:
            judge_res = invoke_judge(self._judge_fn, task, output, det, "general_hybrid_evaluation")

        judge_score = None if judge_res is None else judge_res.get("score")
        final_score = combine_hybrid(det.score, judge_score, self._weights)
        passed = det.passed if judge_score is None else (final_score is not None and final_score >= 0.5)
        rationale = det.rationale + ("; scored by LLM judge" if judge_res is not None else "")

        return format_component_result(
            evaluator=self._det.identifier,
            mode="hybrid",
            score=final_score,
            passed=passed,
            rationale=rationale,
            deterministic=det,
            judge=judge_res,
            needs_judge=(should_judge and judge_res is None),
        )
