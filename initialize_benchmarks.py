#!/usr/bin/env python3
"""Download, normalize, and register the configured public benchmark collection.

No dataset content is committed. Every downloaded source and derived dataset is
hashed into a manifest so a run can be reproduced from the saved artefacts.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from typing import Any
import urllib.request
import zipfile

from config import DEFAULT_CONFIG_PATH, load_config, resolve_path

ROOT = Path(__file__).parent


def fetch_url(url: str, timeout: float) -> bytes:
    with urllib.request.urlopen(url, timeout=timeout) as response:
        return response.read()


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write_jsonl(
    out_dir: Path,
    name: str,
    rows: list[dict[str, Any]],
    source_url: str,
    source_bytes: bytes,
) -> dict[str, Any]:
    path = out_dir / f"{name}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    content = "".join(json.dumps(x, ensure_ascii=False, sort_keys=True) + "\n" for x in rows).encode()
    path.write_bytes(content)
    try:
        rel_path = str(path.relative_to(ROOT))
    except ValueError:
        rel_path = str(path)
    return {
        "name": name,
        "path": rel_path,
        "instances": len(rows),
        "source_url": source_url,
        "source_sha256": digest(source_bytes),
        "normalized_sha256": digest(content),
    }


def parse_gsm8k(data: bytes, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    limit = int(cfg.get("limit", 100))
    category = str(cfg.get("category", "mathematics"))
    evaluator = str(cfg.get("evaluator", "math_numeric"))
    version = str(cfg.get("version", "upstream-master"))
    result = []
    for index, row in enumerate(map(json.loads, data.decode().splitlines())[:limit]):
        answer = row["answer"].rsplit("####", 1)[-1].strip()
        result.append(
            {
                "task_id": f"gsm8k_{index:04d}",
                "category": category,
                "input": row["question"],
                "reference_answer": answer,
                "metadata": {"source": "GSM8K", "split": "test", "version": version, "evaluator": evaluator},
            }
        )
    return result


def parse_humaneval(data: bytes, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    limit = int(cfg.get("limit", 164))
    category = str(cfg.get("category", "coding"))
    evaluator = str(cfg.get("evaluator", "humaneval_harness"))
    version = str(cfg.get("version", "upstream-master"))
    result = []
    for row in list(map(json.loads, gzip.decompress(data).decode().splitlines()))[:limit]:
        result.append(
            {
                "task_id": row["task_id"],
                "category": category,
                "input": row["prompt"],
                "reference_answer": "",
                "metadata": {
                    "source": "HumanEval",
                    "version": version,
                    "evaluator": evaluator,
                    "entry_point": row["entry_point"],
                    "canonical_solution": row["canonical_solution"],
                    "test": row["test"],
                },
            }
        )
    return result


def parse_bbh(data: bytes, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    limit = int(cfg.get("limit", 100))
    category = str(cfg.get("category", "objective"))
    evaluator = str(cfg.get("evaluator", "bbh_exact"))
    version = str(cfg.get("version", "upstream-main"))
    result = []
    archive = zipfile.ZipFile(io.BytesIO(data))
    for name in sorted(x for x in archive.namelist() if "/bbh/" in x and x.endswith(".json")):
        payload = json.loads(archive.read(name))
        task = Path(name).stem
        for index, row in enumerate(payload["examples"]):
            if len(result) >= limit:
                return result
            result.append(
                {
                    "task_id": f"bbh_{task}_{index:04d}",
                    "category": category,
                    "input": row["input"],
                    "reference_answer": row["target"],
                    "metadata": {"source": "BBH", "task": task, "version": version, "evaluator": evaluator},
                }
            )
    return result


_PARSERS = {
    "gsm8k": parse_gsm8k,
    "humaneval": parse_humaneval,
    "bbh": parse_bbh,
}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--database", type=Path, default=None)
    parser.add_argument("--skip-register", action="store_true")
    args = parser.parse_args()

    config = load_config(args.config)
    bench_cfg = config.get("benchmarks", {})
    base_dir = args.config.parent
    out_dir = resolve_path(bench_cfg.get("output_dir", "benchmarks"), base_dir)
    db_path = args.database or resolve_path(config["database"], base_dir)
    http_timeout = float(bench_cfg.get("http_timeout_seconds", 60))
    visibility = str(bench_cfg.get("visibility", "public"))
    sources: dict[str, dict[str, Any]] = bench_cfg.get("sources", {})

    out_dir.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {"schema_version": config.get("schema_version", 1), "sources": {}, "datasets": []}

    for suite_name, src_cfg in sources.items():
        parser_fn = _PARSERS.get(str(src_cfg.get("type", "")))
        if parser_fn is None:
            raise SystemExit(f"Unsupported benchmark type for {suite_name}: {src_cfg.get('type')}")
        raw_bytes = fetch_url(src_cfg["url"], timeout=http_timeout)
        rows = parser_fn(raw_bytes, src_cfg)
        manifest["datasets"].append(write_jsonl(out_dir, suite_name, rows, src_cfg["url"], raw_bytes))

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if not args.skip_register:
        for item in manifest["datasets"]:
            suite = item["name"]
            file_path = resolve_path(item["path"], ROOT)
            completed = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "trajecta_eval.py"),
                    "--config",
                    str(args.config),
                    "--database",
                    str(db_path),
                    "import-dataset",
                    "--suite",
                    suite,
                    "--file",
                    str(file_path),
                ],
                capture_output=True,
                text=True,
            )
            if completed.returncode:
                raise SystemExit(completed.stderr or completed.stdout)
            subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "trajecta_eval.py"),
                    "--config",
                    str(args.config),
                    "--database",
                    str(db_path),
                    "register-benchmark",
                    "--name",
                    suite,
                    "--suite",
                    suite,
                    "--visibility",
                    visibility,
                    "--description",
                    f"Source: {item['source_url']}",
                ],
                check=True,
            )

    print(json.dumps({"ok": True, "manifest": str((out_dir / "manifest.json").resolve()), "datasets": manifest["datasets"]}, indent=2))


if __name__ == "__main__":
    main()
