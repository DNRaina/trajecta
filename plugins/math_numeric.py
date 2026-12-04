from __future__ import annotations
import re
from decimal import Decimal, InvalidOperation
from .base import EvaluationResult

class MathNumericEvaluator:
    identifier = "math_numeric"
    version = "1.0.0"
    _number = re.compile(r"(?<![\w.])-?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:/\d+)?")
    def _value(self, text: str) -> Decimal | None:
        matches = self._number.findall(text.replace("$", ""))
        if not matches: return None
        token = matches[-1].replace(",", "")
        try:
            if "/" in token:
                left, right = token.split("/", 1)
                return Decimal(left) / Decimal(right)
            return Decimal(token)
        except (InvalidOperation, ZeroDivisionError): return None
    def evaluate(self, task, output):
        expected = self._value(task["reference_answer"])
        actual = self._value(output)
        if expected is None: return EvaluationResult(None, None, "reference has no parseable numeric answer", {})
        if actual is None: return EvaluationResult(0.0, False, "output has no parseable numeric answer", {})
        passed = actual == expected
        return EvaluationResult(float(passed), passed, "numeric values compared exactly", {"expected":str(expected),"actual":str(actual)})
