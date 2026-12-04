from __future__ import annotations
from .base import EvaluationResult

class HumanEvalHarnessEvaluator:
    identifier = "humaneval_harness"
    version = "1.0.0"
    def evaluate(self, task, output):
        return EvaluationResult(None, None, "requires an isolated harness executor; host execution is intentionally disabled", {"required_capability":"coding-sandbox"})
