"""Dataset contracts for Trajecta benchmark adapters.

Adapters normalize source-specific formats into DatasetRecord. They must retain
source provenance and never replace a benchmark's original evaluator/harness.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass
import json
from pathlib import Path
from typing import Any, Iterator


@dataclass(frozen=True)
class DatasetRecord:
    task_id: str
    category: str
    input: str
    reference_answer: str
    metadata: dict[str, Any]

    def normalized(self) -> dict[str, Any]:
        return asdict(self)


class EvaluationDataset(ABC):
    """Common contract; execution code depends only on this interface."""

    @abstractmethod
    def load(self) -> Iterator[DatasetRecord]:
        """Yield records in a deterministic order."""

    @abstractmethod
    def get_task(self, task_id: str) -> DatasetRecord:
        """Return one normalized record."""

    @abstractmethod
    def get_reference(self, task_id: str) -> str:
        """Return the source reference; this is not necessarily the evaluator."""

    @abstractmethod
    def get_evaluator(self) -> str:
        """Return the evaluator identifier or original harness reference."""


class JsonlDataset(EvaluationDataset):
    """Adapter for the portable JSONL interchange format used by the CLI."""

    def __init__(self, path: Path, evaluator: str = "exact_text/v1") -> None:
        self.path = path
        self.evaluator = evaluator
        self._records: dict[str, DatasetRecord] | None = None

    def _load_all(self) -> dict[str, DatasetRecord]:
        if self._records is not None:
            return self._records
        records: dict[str, DatasetRecord] = {}
        for number, line in enumerate(self.path.read_text(encoding="utf-8").splitlines(), 1):
            if not line.strip():
                continue
            raw = json.loads(line)
            task_id = raw.get("task_id", raw.get("case_id"))
            reference = raw.get("reference_answer", raw.get("expected"))
            category = raw.get("category", "unspecified")
            metadata = raw.get("metadata", {})
            if not all(isinstance(value, str) and value for value in (task_id, category, raw.get("input"))) or not isinstance(reference, str):
                raise ValueError(f"line {number}: task_id, category, input, and reference_answer are required strings")
            if not isinstance(metadata, dict) or task_id in records:
                raise ValueError(f"line {number}: invalid metadata or duplicate task_id")
            records[task_id] = DatasetRecord(task_id, category, raw["input"], reference, metadata)
        if not records:
            raise ValueError("dataset contains no JSONL records")
        self._records = records
        return records

    def load(self) -> Iterator[DatasetRecord]:
        yield from (self._load_all()[task_id] for task_id in sorted(self._load_all()))

    def get_task(self, task_id: str) -> DatasetRecord:
        return self._load_all()[task_id]

    def get_reference(self, task_id: str) -> str:
        return self.get_task(task_id).reference_answer

    def get_evaluator(self) -> str:
        return self.evaluator
