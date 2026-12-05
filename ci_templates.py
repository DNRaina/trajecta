"""Machine-readable discovery manifest and CI/CD pipeline template generators."""
from __future__ import annotations

from pathlib import Path
from typing import Any


def build_agent_manifest(config: dict[str, Any]) -> dict[str, Any]:
    """Return a single JSON contract describing how agents read and wire Trajecta in CI/CD."""
    return {
        "schema_version": 1,
        "tool": "trajecta",
        "entrypoint": "python trajecta.py",
        "python_requires": ">=3.10",
        "dependencies": [],
        "exit_codes": {
            "0": "Success / CI gate passed",
            "1": "CI regression gate failed (score, failure rate, or p95 latency exceeded budget)",
            "2": "Usage error, invalid config/input, or missing comparable delta",
        },
        "files": {
            "config": "trajecta.config.json",
            "dockerfile": config.get("docker", {}).get("dockerfile", "Dockerfile"),
            "database": config.get("database", ".trajecta/evaluations.sqlite3"),
            "agent_instructions": "AGENTS.md",
        },
        "contracts": {
            "adapter_json": {
                "required": ["command"],
                "optional": ["timeout_seconds", "environment", "strict_stderr", "require_zero_exit"],
                "example": {"command": ["python", "examples/mock_agent.py"], "timeout_seconds": 60, "strict_stderr": True},
            },
            "agent_wire_protocol": {
                "stdin_json_line": ["case_id", "input", "metadata", "run_id", "repetition", "seed"],
                "stdout_json": {"required": {"output": "string"}, "optional": "any metadata keys"},
            },
            "judge_wire_protocol": {
                "builtin_flag": "--judge builtin (or judge.adapter='builtin' in trajecta.config.json)",
                "supported_providers": ["openai", "gemini", "anthropic"],
                "api_key_env_vars": ["TRAJECTA_JUDGE_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY"],
                "stdin_json_line": ["run_id", "repetition", "case_id", "input", "output", "expected", "category"],
                "stdout_json": {"required": {"output": "string", "score": "number in [0, 1]"}},
            },
            "dataset_jsonl": {
                "required": ["task_id (or case_id)", "input", "reference_answer (or expected; '' allowed)"],
                "optional": ["category", "metadata"],
            },
        },
        "commands": {
            "describe": "Print this machine-readable capability and contract manifest.",
            "init": "Create trajecta.config.json, Dockerfile, SQLite DB, examples/sample_dataset.jsonl, examples/mock_agent.py; optionally launch Docker sandbox.",
            "import-dataset": "Import a JSONL dataset into a named suite (--suite, --file, --replace).",
            "run": "Execute adapter across repetitions; tracks pass@k, pass^k, flakiness, p50/p95 latency, git commit/branch/dirty, exit_code, stderr.",
            "report": "Export run report as JSON or self-contained static HTML (--output report.html).",
            "compare": "Pairwise compare --baseline and --candidate runs on the same suite/dataset hash.",
            "diff": "Print terminal PASS->FAIL / FAIL->PASS diff with exact stdin and truncated stdout/stderr.",
            "ci": "All-in-one CI runner: init -> import-dataset -> baseline/candidate runs -> HTML report -> compare -> CI gate -> auto-diff on failure.",
            "setup-ci": "Generate ready-to-commit CI/CD pipeline files (--provider github|gitlab|shell).",
        },
        "quickstart_ci": [
            "python trajecta.py init --skip-docker",
            "python trajecta.py ci --suite sample --dataset examples/sample_dataset.jsonl --baseline-adapter examples/mock_agent.json --candidate-adapter examples/mock_agent.json --skip-docker --output-dir reports",
        ],
        "config_defaults": config,
    }


def render_github_workflow(
    *,
    suite: str = "sample",
    dataset: str = "examples/sample_dataset.jsonl",
    baseline_adapter: str = "examples/mock_agent.json",
    candidate_adapter: str = "examples/mock_agent.json",
    repetitions: int = 10,
    config_path: str = "trajecta.config.json",
    strict_stderr: bool = True,
    skip_docker: bool = True,
    max_regression: float = 0.0,
    max_p95_latency_increase_pct: float | None = 20.0,
) -> str:
    """Render a self-contained GitHub Actions workflow for Trajecta evaluation & gating."""
    flags = [
        f"--config {config_path}",
        "ci",
        f"--suite {suite}",
        f"--dataset {dataset}",
        f"--baseline-adapter {baseline_adapter}",
        f"--candidate-adapter {candidate_adapter}",
        f"--repetitions {repetitions}",
        f"--max-regression {max_regression}",
        "--output-dir reports",
    ]
    if max_p95_latency_increase_pct is not None:
        flags.append(f"--max-p95-latency-increase-pct {max_p95_latency_increase_pct}")
    if strict_stderr:
        flags.append("--strict-stderr")
    if skip_docker:
        flags.append("--skip-docker")
    ci_cmd = " \\\n            ".join(["python trajecta.py", *flags])

    return f"""name: Trajecta Agent Evaluation

on:
  pull_request:
  push:
    branches: [main]
  workflow_dispatch:

jobs:
  trajecta-eval:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.10"

      - name: Run unit tests
        run: python -m unittest discover -s tests -v

      - name: Run Trajecta CI evaluation and regression gate
        run: |
          {ci_cmd}

      - name: Upload Trajecta HTML report & comparison artifacts
        if: always()
        uses: actions/upload-artifact@v4
        with:
          name: trajecta-reports
          path: reports/
"""


def render_gitlab_ci(
    *,
    suite: str = "sample",
    dataset: str = "examples/sample_dataset.jsonl",
    baseline_adapter: str = "examples/mock_agent.json",
    candidate_adapter: str = "examples/mock_agent.json",
    repetitions: int = 10,
    config_path: str = "trajecta.config.json",
    strict_stderr: bool = True,
    skip_docker: bool = True,
    max_regression: float = 0.0,
    max_p95_latency_increase_pct: float | None = 20.0,
) -> str:
    """Render a GitLab CI job snippet for Trajecta evaluation & gating."""
    flags = [
        f"--config {config_path}",
        "ci",
        f"--suite {suite}",
        f"--dataset {dataset}",
        f"--baseline-adapter {baseline_adapter}",
        f"--candidate-adapter {candidate_adapter}",
        f"--repetitions {repetitions}",
        f"--max-regression {max_regression}",
        "--output-dir reports",
    ]
    if max_p95_latency_increase_pct is not None:
        flags.append(f"--max-p95-latency-increase-pct {max_p95_latency_increase_pct}")
    if strict_stderr:
        flags.append("--strict-stderr")
    if skip_docker:
        flags.append("--skip-docker")
    ci_cmd = " ".join(["python trajecta.py", *flags])

    return f"""trajecta_eval:
  image: python:3.10-slim
  stage: test
  script:
    - python -m unittest discover -s tests -v
    - {ci_cmd}
  artifacts:
    when: always
    paths:
      - reports/
"""


def render_shell_ci(
    *,
    suite: str = "sample",
    dataset: str = "examples/sample_dataset.jsonl",
    baseline_adapter: str = "examples/mock_agent.json",
    candidate_adapter: str = "examples/mock_agent.json",
    repetitions: int = 10,
    config_path: str = "trajecta.config.json",
    strict_stderr: bool = True,
    skip_docker: bool = True,
    max_regression: float = 0.0,
    max_p95_latency_increase_pct: float | None = 20.0,
) -> str:
    """Render a portable POSIX CI shell runner script."""
    flags = [
        f"--config \"{config_path}\"",
        "ci",
        f"--suite \"{suite}\"",
        f"--dataset \"{dataset}\"",
        f"--baseline-adapter \"{baseline_adapter}\"",
        f"--candidate-adapter \"{candidate_adapter}\"",
        f"--repetitions {repetitions}",
        f"--max-regression {max_regression}",
        "--output-dir reports",
    ]
    if max_p95_latency_increase_pct is not None:
        flags.append(f"--max-p95-latency-increase-pct {max_p95_latency_increase_pct}")
    if strict_stderr:
        flags.append("--strict-stderr")
    if skip_docker:
        flags.append("--skip-docker")
    ci_cmd = " ".join(["python trajecta.py", *flags])

    return f"""#!/usr/bin/env sh
set -eu
python -m unittest discover -s tests -v
{ci_cmd}
"""


DEFAULT_TEMPLATE_PATHS = {
    "github": Path(".github/workflows/trajecta-eval.yml"),
    "gitlab": Path("ci/gitlab-ci.trajecta.yml"),
    "shell": Path("ci/run_trajecta_ci.sh"),
}

_RENDERERS = {
    "github": render_github_workflow,
    "gitlab": render_gitlab_ci,
    "shell": render_shell_ci,
}


def write_ci_template(provider: str, output_path: Path | None = None, **kwargs: Any) -> Path:
    """Generate and write a CI/CD pipeline configuration for *provider*."""
    if provider not in _RENDERERS:
        raise ValueError(f"unsupported CI provider: {provider}")
    target = output_path or DEFAULT_TEMPLATE_PATHS[provider]
    target.parent.mkdir(parents=True, exist_ok=True)
    content = _RENDERERS[provider](**kwargs)
    target.write_text(content, encoding="utf-8")
    return target
