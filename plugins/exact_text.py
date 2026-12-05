from __future__ import annotations

from .base import EvaluationResult


class ExactTextEvaluator:
    """Deterministic exact-match evaluator for strict text and exact I/O sequences."""

    identifier = "exact_text"
    version = "1.0.0"

    def evaluate(self, task: dict, output: str) -> EvaluationResult:
        expected = task.get("reference_answer", "")
        meta = task.get("metadata") or {}
        if isinstance(meta.get("exact_io_sequences"), list) and meta["exact_io_sequences"]:
            # Exact input/output sequence check: output must match expected verbatim.
            passed = output == expected
            return EvaluationResult(
                float(passed),
                passed,
                "exact input/output sequence match",
                {"exact_io": True},
            )
        passed = output == expected
        return EvaluationResult(float(passed), passed, "exact string match", {"exact_io": bool(meta.get("require_exact_io"))})
