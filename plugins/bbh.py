from __future__ import annotations
import re
from .base import EvaluationResult

class BBHExactEvaluator:
    identifier = "bbh_exact"
    version = "1.0.0"
    def evaluate(self, task, output):
        normalize=lambda value: re.sub(r"\s+", " ", value.strip().casefold())
        passed = normalize(output) == normalize(task["reference_answer"])
        return EvaluationResult(float(passed), passed, "casefolded whitespace-normalized exact match", {})
