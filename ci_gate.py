#!/usr/bin/env python3
"""Fail locally or in any CI system when a comparison exceeds a score, failure, or latency budget."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from config import DEFAULT_CONFIG_PATH, load_config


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
    delta = data.get("score_delta")
    if delta is None:
        print("CI gate: no comparable score delta", file=sys.stderr)
        raise SystemExit(2)

    fail_delta = data.get("failure_rate_delta")
    if fail_delta is not None and fail_delta > max_fail_inc:
        print(
            f"CI gate failed: failure rate delta {fail_delta:.6f} exceeds {max_fail_inc:.6f}",
            file=sys.stderr,
        )
        raise SystemExit(1)

    p95_delta_pct = data.get("latency_p95_delta_pct")
    if max_p95_inc_pct is not None and p95_delta_pct is not None and p95_delta_pct > max_p95_inc_pct:
        print(
            f"CI gate failed: p95 latency jump {p95_delta_pct:.2f}% exceeds {max_p95_inc_pct:.2f}%",
            file=sys.stderr,
        )
        raise SystemExit(1)

    if delta < -max_regression:
        print(
            f"CI gate failed: score delta {delta:.6f} is below {-max_regression:.6f}",
            file=sys.stderr,
        )
        raise SystemExit(1)

    print(f"CI gate passed: score delta {delta:.6f}")


if __name__ == "__main__":
    main()
