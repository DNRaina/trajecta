"""Coding evaluator component; requires an isolated container/VM harness."""
from __future__ import annotations

from typing import Any

from plugins.exact_text import ExactTextEvaluator
from plugins.humaneval import HumanEvalHarnessEvaluator

from .hybrid import format_component_result
from .protocol import EvaluatorComponent


class CodingEvaluatorComponent(EvaluatorComponent):
    """Routes coding tasks to isolated sandbox execution or strict exact I/O matching."""

    def __init__(self, executor: Any | None = None) -> None:
        self._harness = HumanEvalHarnessEvaluator(executor=executor)
        self._exact_io = ExactTextEvaluator()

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

        det = self._harness.evaluate(task, output)
        return format_component_result(
            evaluator=self._harness.identifier,
            mode="sandbox_only",
            score=det.score,
            passed=det.passed,
            rationale=det.rationale,
            deterministic=det,
            needs_judge=False,
        )
