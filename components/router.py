"""Config-driven evaluation router connecting datasets, components, plugins, and judges."""
from __future__ import annotations

from typing import Any

from plugins.exact_text import ExactTextEvaluator
from plugins.registry import normalize_identifier

from .coding import CodingEvaluatorComponent
from .hybrid import JudgeFn, format_component_result
from .math import MathEvaluatorComponent
from .reasoning import HybridEvaluatorComponent, ObjectiveEvaluatorComponent


class EvaluationRouter:
    """Routes tasks to the configured evaluator component based on task type & metadata."""

    def __init__(
        self,
        config: dict[str, Any],
        judge_fn: JudgeFn | None = None,
        coding_executor: Any | None = None,
    ) -> None:
        self.config = config
        self.eval_cfg = config.get("evaluation", {})
        self.weights = self.eval_cfg.get("hybrid_weights", {"deterministic": 0.5, "judge": 0.5})
        self.judge_fn = judge_fn
        self.coding_executor = coding_executor

        self._math = MathEvaluatorComponent(
            judge_fn=judge_fn,
            policy=str(self.eval_cfg.get("math_judge_policy", "if_needed")),
            hybrid_weights=self.weights,
        )
        self._objective = ObjectiveEvaluatorComponent(
            judge_fn=judge_fn,
            policy=str(self.eval_cfg.get("objective_judge_policy", "when_available")),
            hybrid_weights=self.weights,
        )
        self._coding = CodingEvaluatorComponent(executor=coding_executor)
        self._exact_io = ExactTextEvaluator()
        self._hybrid = HybridEvaluatorComponent(
            judge_fn=judge_fn,
            policy=str(self.eval_cfg.get("other_judge_policy", "when_available")),
            hybrid_weights=self.weights,
            deterministic_evaluator=normalize_identifier(str(self.eval_cfg.get("default_evaluator", "bbh_exact"))),
        )

    def resolve_mode(self, task: dict[str, Any]) -> tuple[str, str]:
        """Return (mode, evaluator_name) for *task* using config routing rules."""
        meta = task.get("metadata") or {}
        if meta.get("require_exact_io"):
            return "exact_io", "exact_text"

        explicit_eval = meta.get("evaluator")
        if isinstance(explicit_eval, str) and explicit_eval:
            norm = normalize_identifier(explicit_eval)
            if norm == "exact_text":
                return "exact_io" if meta.get("exact_io_sequences") else "hybrid", "exact_text"
            if norm == "math_numeric":
                return "math_hybrid", "math_numeric"
            if norm == "humaneval_harness":
                return "sandbox_only", "humaneval_harness"
            if norm == "bbh_exact":
                category = str(task.get("category") or meta.get("category") or "objective").lower()
                if category in ("objective", "reasoning"):
                    return "objective_hybrid", "bbh_exact"
                return "hybrid", "bbh_exact"

        category = str(task.get("category") or meta.get("category") or "unspecified").lower()
        routing = self.eval_cfg.get("category_routing", {})
        route = routing.get(category) or self.eval_cfg.get("default_route", {})
        return str(route.get("mode", "hybrid")), normalize_identifier(str(route.get("evaluator", "bbh_exact")))

    def evaluate(self, task: dict[str, Any], output: str) -> dict[str, Any]:
        """Evaluate *output* for *task* using the resolved component."""
        mode, _ = self.resolve_mode(task)
        if mode == "exact_io":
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
        if mode == "math_hybrid":
            return self._math.evaluate(task, output)
        if mode == "sandbox_only":
            return self._coding.evaluate(task, output)
        if mode == "objective_hybrid":
            return self._objective.evaluate(task, output)
        return self._hybrid.evaluate(task, output)
