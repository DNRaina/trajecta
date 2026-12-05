from __future__ import annotations

from typing import Any

from .base import EvaluationResult


class HumanEvalHarnessEvaluator:
    identifier = "humaneval_harness"
    version = "1.0.0"

    def __init__(self, executor: Any | None = None) -> None:
        self._executor = executor

    def evaluate(self, task, output):
        if self._executor is None:
            return EvaluationResult(
                None,
                None,
                "requires an isolated harness executor; host execution is intentionally disabled",
                {"required_capability": "coding-sandbox"},
            )
        meta = task.get("metadata") or {}
        request = {
            "task_id": task.get("task_id", ""),
            "prompt": task.get("input", ""),
            "completion": output,
            "test": meta.get("test", ""),
            "entry_point": meta.get("entry_point", ""),
        }
        res = self._executor.execute(request)
        return EvaluationResult(
            res.get("score"),
            res.get("passed"),
            res.get("rationale", res.get("error") or "sandbox execution completed"),
            {k: v for k, v in res.items() if k not in ("score", "passed", "rationale")},
        )
