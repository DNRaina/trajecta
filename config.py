"""Central configuration loader and project scaffolding for Trajecta."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

DEFAULT_CONFIG_PATH = Path("trajecta.config.json")

DEFAULT_DOCKERFILE = """\
FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1 \\
    PYTHONPATH=/workspace

RUN useradd --create-home --shell /bin/bash trajecta
WORKDIR /workspace
RUN chown trajecta:trajecta /workspace

USER trajecta

CMD ["python", "-c", "import time; [time.sleep(3600) for _ in iter(int, 1)]"]
"""

DEFAULT_CONFIG: dict[str, Any] = {
    "schema_version": 1,
    "database": ".trajecta/evaluations.sqlite3",
    "adapter": {
        "default_timeout_seconds": 60,
    },
    "run": {
        "min_repetitions": 10,
        "max_repetitions": 50,
        "default_repetitions": 10,
        "default_seed": 0,
    },
    "docker": {
        "dockerfile": "Dockerfile",
        "image": "trajecta-sandbox:latest",
        "container_name": "trajecta-sandbox",
        "workdir": "/workspace",
        "network": "none",
        "memory_limit": "512m",
        "cpus": "1.0",
        "timeout_seconds": 15,
        "launch_on_init": True,
        "require_docker": False,
    },
    "judge": {
        "adapter": None,
    },
    "evaluation": {
        "default_evaluator": "bbh_exact",
        "hybrid_weights": {
            "deterministic": 0.5,
            "judge": 0.5,
        },
        "math_judge_policy": "if_needed",
        "objective_judge_policy": "when_available",
        "other_judge_policy": "when_available",
        "category_routing": {
            "mathematics": {
                "evaluator": "math_numeric",
                "mode": "math_hybrid",
                "exact_io_evaluator": "exact_text",
            },
            "math": {
                "evaluator": "math_numeric",
                "mode": "math_hybrid",
                "exact_io_evaluator": "exact_text",
            },
            "coding": {
                "evaluator": "humaneval_harness",
                "mode": "sandbox_only",
                "exact_io_evaluator": "exact_text",
            },
            "code": {
                "evaluator": "humaneval_harness",
                "mode": "sandbox_only",
                "exact_io_evaluator": "exact_text",
            },
            "objective": {
                "evaluator": "bbh_exact",
                "mode": "objective_hybrid",
                "exact_io_evaluator": "exact_text",
            },
            "reasoning": {
                "evaluator": "bbh_exact",
                "mode": "objective_hybrid",
                "exact_io_evaluator": "exact_text",
            },
        },
        "default_route": {
            "evaluator": "bbh_exact",
            "mode": "hybrid",
            "exact_io_evaluator": "exact_text",
        },
    },
    "benchmarks": {
        "output_dir": "benchmarks",
        "http_timeout_seconds": 60,
        "visibility": "public",
        "sources": {
            "gsm8k_weekend": {
                "type": "gsm8k",
                "url": "https://raw.githubusercontent.com/openai/grade-school-math/master/grade_school_math/data/test.jsonl",
                "limit": 100,
                "category": "mathematics",
                "evaluator": "math_numeric",
                "version": "upstream-master",
            },
            "humaneval": {
                "type": "humaneval",
                "url": "https://raw.githubusercontent.com/openai/human-eval/master/data/HumanEval.jsonl.gz",
                "limit": 164,
                "category": "coding",
                "evaluator": "humaneval_harness",
                "version": "upstream-master",
            },
            "bbh_weekend": {
                "type": "bbh",
                "url": "https://github.com/suzgunmirac/BIG-Bench-Hard/archive/refs/heads/main.zip",
                "limit": 100,
                "category": "objective",
                "evaluator": "bbh_exact",
                "version": "upstream-main",
            },
        },
    },
    "ci_gate": {
        "max_regression": 0.0,
        "max_failure_rate_increase": 0.0,
    },
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Recursively merge *override* into a copy of *base*."""
    merged = deepcopy(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load configuration from *path* (if present) merged over defaults."""
    target = path or DEFAULT_CONFIG_PATH
    if not target.exists():
        return deepcopy(DEFAULT_CONFIG)
    raw = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"config file must contain a JSON object: {target}")
    return deep_merge(DEFAULT_CONFIG, raw)


def resolve_path(raw_path: str | Path, base_dir: Path | None = None) -> Path:
    """Resolve *raw_path* relative to *base_dir* when it is not absolute."""
    candidate = Path(raw_path)
    if candidate.is_absolute() or base_dir is None:
        return candidate
    return base_dir / candidate


def ensure_project_files(
    config_path: Path | None = None,
    dockerfile_path: Path | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Ensure config and Dockerfile exist, returning merged config and file status."""
    cfg_path = config_path or DEFAULT_CONFIG_PATH
    cfg_created = False
    if overwrite or not cfg_path.exists():
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
        cfg_created = True

    config = load_config(cfg_path)
    base_dir = cfg_path.parent
    df_target = dockerfile_path or resolve_path(config["docker"]["dockerfile"], base_dir)
    df_created = False
    if overwrite or not df_target.exists():
        df_target.parent.mkdir(parents=True, exist_ok=True)
        df_target.write_text(DEFAULT_DOCKERFILE, encoding="utf-8")
        df_created = True

    return {
        "config": config,
        "config_path": cfg_path,
        "config_created": cfg_created,
        "dockerfile_path": df_target,
        "dockerfile_created": df_created,
    }
