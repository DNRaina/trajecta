"""Stability metrics (pass@k, pass^k, flakiness), latency percentiles, and Git tagging."""
from __future__ import annotations

import math
from pathlib import Path
import subprocess
from typing import Any


def percentile(values: list[float], pct: float) -> float | None:
    """Compute linear-interpolated percentile in [0, 100] over *values*."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (pct / 100.0) * (len(ordered) - 1)
    low = int(math.floor(rank))
    high = int(math.ceil(rank))
    if low == high:
        return ordered[low]
    weight = rank - low
    return ordered[low] * (1.0 - weight) + ordered[high] * weight


def stats(xs: list[float]) -> dict[str, Any]:
    """Compute count, mean, min, max, stddev, p50, and p95 over *xs*."""
    if not xs:
        return {
            "count": 0,
            "mean": None,
            "min": None,
            "max": None,
            "stddev": None,
            "p50": None,
            "p95": None,
        }
    mean = sum(xs) / len(xs)
    return {
        "count": len(xs),
        "mean": mean,
        "min": min(xs),
        "max": max(xs),
        "stddev": math.sqrt(sum((x - mean) ** 2 for x in xs) / len(xs)),
        "p50": percentile(xs, 50.0),
        "p95": percentile(xs, 95.0),
    }


def pass_at_k(n: int, c: int, k: int) -> float | None:
    """Unbiased estimator for P(at least 1 of k attempts succeeds)."""
    if k <= 0 or n <= 0 or k > n:
        return None
    if n - c < k:
        return 1.0
    return 1.0 - (math.comb(n - c, k) / math.comb(n, k))


def pass_pow_k(n: int, c: int, k: int) -> float | None:
    """Unbiased estimator for P(all k attempts succeed)."""
    if k <= 0 or n <= 0 or k > n:
        return None
    if c < k:
        return 0.0
    return math.comb(c, k) / math.comb(n, k)


def compute_stability(
    attempts: list[dict[str, Any]],
    k_values: list[int] | None = None,
    flakiness_band: tuple[float, float] = (0.4, 0.6),
) -> dict[str, Any]:
    """Compute per-case and aggregate pass@k, pass^k, flakiness flags, and latency stats."""
    by_case: dict[str, list[dict[str, Any]]] = {}
    for row in attempts:
        by_case.setdefault(row["case_id"], []).append(row)

    band_low, band_high = float(flakiness_band[0]), float(flakiness_band[1])
    base_ks = [int(k) for k in (k_values or [1, 3, 5, 10]) if int(k) >= 1]

    per_case: list[dict[str, Any]] = []
    flaky_cases: list[str] = []
    agg_at: dict[str, list[float]] = {}
    agg_pow: dict[str, list[float]] = {}

    for case_id in sorted(by_case):
        group = sorted(by_case[case_id], key=lambda r: r["repetition"])
        n = len(group)
        c = sum(1 for r in group if r.get("passed") == 1)
        pass_rate = c / n if n else 0.0
        flaky = n >= 2 and band_low <= pass_rate <= band_high
        if flaky:
            flaky_cases.append(case_id)

        effective_ks = sorted(set(k for k in base_ks if k <= n) | ({1, n} if n >= 1 else set()))
        at_map: dict[str, float] = {}
        pow_map: dict[str, float] = {}
        for k in effective_ks:
            val_at = pass_at_k(n, c, k)
            val_pow = pass_pow_k(n, c, k)
            if val_at is not None:
                at_map[str(k)] = val_at
                agg_at.setdefault(str(k), []).append(val_at)
            if val_pow is not None:
                pow_map[str(k)] = val_pow
                agg_pow.setdefault(str(k), []).append(val_pow)

        durations = [float(r["duration_ms"]) for r in group if r.get("duration_ms") is not None]
        scores = [float(r["score"]) for r in group if r.get("score") is not None]
        per_case.append(
            {
                "case_id": case_id,
                "attempts": n,
                "passed": c,
                "failures": sum(1 for r in group if r.get("error") is not None),
                "pass_rate": pass_rate,
                "flaky": flaky,
                "pass_at_k": at_map,
                "pass_pow_k": pow_map,
                "score": stats(scores),
                "duration_ms": stats(durations),
            }
        )

    return {
        "per_case": per_case,
        "flaky_cases": flaky_cases,
        "pass_at_k": {k: sum(vals) / len(vals) for k, vals in sorted(agg_at.items(), key=lambda x: int(x[0])) if vals},
        "pass_pow_k": {k: sum(vals) / len(vals) for k, vals in sorted(agg_pow.items(), key=lambda x: int(x[0])) if vals},
    }


def _git_cmd(args: list[str], cwd: Path | None = None) -> str | None:
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.strip()


def capture_git_metadata(cwd: Path | None = None) -> dict[str, Any]:
    """Capture short commit SHA, branch name, and dirty-tree status safely."""
    commit = _git_cmd(["rev-parse", "--short", "HEAD"], cwd=cwd)
    branch = _git_cmd(["rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd)
    porcelain = _git_cmd(["status", "--porcelain"], cwd=cwd)
    dirty = None if porcelain is None else bool(porcelain)
    return {
        "commit": commit,
        "branch": branch,
        "dirty": dirty,
    }
