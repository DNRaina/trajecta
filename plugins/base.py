from __future__ import annotations
from dataclasses import dataclass
from typing import Any, Protocol

@dataclass(frozen=True)
class EvaluationResult:
    score: float | None
    passed: bool | None
    rationale: str
    metadata: dict[str, Any]

class Evaluator(Protocol):
    identifier: str
    version: str
    def evaluate(self, task: dict[str, Any], output: str) -> EvaluationResult: ...
