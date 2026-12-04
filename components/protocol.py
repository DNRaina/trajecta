from __future__ import annotations
from typing import Protocol

class ExecutionComponent(Protocol):
    def execute(self, request: dict) -> dict: ...

class EvaluatorComponent(Protocol):
    def evaluate(self, task: dict, output: str) -> dict: ...
