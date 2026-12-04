#!/usr/bin/env python3
"""Fail locally or in any CI system when a comparison exceeds a regression budget."""
import argparse, json, sys
from pathlib import Path

parser=argparse.ArgumentParser()
parser.add_argument("--comparison",type=Path,required=True)
parser.add_argument("--max-regression",type=float,default=0.0)
args=parser.parse_args()
data=json.loads(args.comparison.read_text(encoding="utf-8"))
delta=data.get("score_delta")
if delta is None:
    print("CI gate: no comparable score delta", file=sys.stderr); raise SystemExit(2)
if delta < -args.max_regression:
    print(f"CI gate failed: score delta {delta:.6f} is below {-args.max_regression:.6f}",file=sys.stderr); raise SystemExit(1)
print(f"CI gate passed: score delta {delta:.6f}")
