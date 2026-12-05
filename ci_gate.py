#!/usr/bin/env python3
"""Fail locally or in any CI system when a comparison exceeds a score, failure, or latency budget."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from config import DEFAULT_CONFIG_PATH, load_config


def evaluate_ci_gate(
    data: dict[str, Any],
    *,
    max_regression: float = 0.0,
    max_failure_rate_increase: float = 0.0,
    max_p95_latency_increase_pct: float | None = None,
) -> tuple[int, str]:
    """Evaluate *data* against CI budgets and return (exit_code, message)."""
    delta = data.get("score_delta")
    if delta is None:
        return 2, "CI gate: no comparable score delta"

    fail_delta = data.get("failure_rate_delta")
    if fail_delta is not None and fail_delta > max_failure_rate_increase:
        return 1, f"CI gate failed: failure rate delta {fail_delta:.6f} exceeds {max_failure_rate_increase:.6f}"

    p95_delta_pct = data.get("latency_p95_delta_pct")
    if max_p95_latency_increase_pct is not None and p95_delta_pct is not None and p95_delta_pct > max_p95_latency_increase_pct:
        return 1, f"CI gate failed: p95 latency jump {p95_delta_pct:.2f}% exceeds {max_p95_latency_increase_pct:.2f}%"

    if delta < -max_regression:
        return 1, f"CI gate failed: score delta {delta:.6f} is below {-max_regression:.6f}"

    return 0, f"CI gate passed: score delta {delta:.6f}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--max-regression", type=float, default=None)
    parser.add_argument("--max-failure-rate-increase", type=float, default=None)
    parser.add_argument("--max-p95-latency-increase-pct", type=float, default=None)
    args = parser.parse_args()

    config = load_config(args.config)
    gate_cfg = config.get("ci_gate", {})
    max_regression = args.max_regression if args.max_regression is not None else float(gate_cfg.get("max_regression", 0.0))
    max_fail_inc = (
        args.max_failure_rate_increase
        if args.max_failure_rate_increase is not None
        else float(gate_cfg.get("max_failure_rate_increase", 0.0))
    )
    cfg_p95 = gate_cfg.get("max_p95_latency_increase_pct")
    max_p95_inc_pct = (
        args.max_p95_latency_increase_pct
        if args.max_p95_latency_increase_pct is not None
        else (None if cfg_p95 is None else float(cfg_p95))
    )

    data = json.loads(args.comparison.read_text(encoding="utf-8"))
    code, message = evaluate_ci_gate(
        data,
        max_regression=max_regression,
        max_failure_rate_increase=max_fail_inc,
        max_p95_latency_increase_pct=max_p95_inc_pct,
    )
    stream = sys.stdout if code == 0 else sys.stderr
    print(message, file=stream)
    raise SystemExit(code)


if __name__ == "__main__":
    main()
