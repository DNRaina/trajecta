#!/usr/bin/env python3
"""Reproducible local dataset evaluation for command-line agents."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from typing import Any
import uuid

from ci_gate import evaluate_ci_gate
from ci_templates import build_agent_manifest, write_ci_template
from components.docker_sandbox import DockerCodingExecutor, launch_sandbox
from components.router import EvaluationRouter
from config import DEFAULT_CONFIG_PATH, ensure_project_files, load_config, resolve_path
from dataset_interface import JsonlDataset
from html_report import render_dashboard_html, render_run_report_html
from metrics import capture_git_metadata, compute_stability, stats


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def emit(payload: Any) -> None:
    print(json.dumps(payload, ensure_ascii=False, sort_keys=True))


def fail(message: str, code: int = 2) -> None:
    emit({"ok": False, "error": message})
    raise SystemExit(code)


def canon(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha(value: Any) -> str:
    return hashlib.sha256(canon(value).encode()).hexdigest()


def parse_obj(raw: str, name: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        fail(f"{name} must be valid JSON: {exc.msg}")
    if not isinstance(parsed, dict):
        fail(f"{name} must be a JSON object")
    return parsed


def resolve_db_path(args: argparse.Namespace, config: dict[str, Any]) -> Path:
    if getattr(args, "database", None) is not None:
        return args.database
    config_path: Path = getattr(args, "config", DEFAULT_CONFIG_PATH)
    return resolve_path(config["database"], config_path.parent)


def db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def _ensure_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    for col_name, col_def in columns.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS suites(
            name TEXT PRIMARY KEY,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS cases(
            suite TEXT NOT NULL REFERENCES suites(name) ON DELETE CASCADE,
            case_id TEXT NOT NULL,
            input_text TEXT NOT NULL,
            expected_text TEXT NOT NULL,
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY(suite, case_id)
        );
        CREATE TABLE IF NOT EXISTS runs(
            run_id TEXT PRIMARY KEY,
            suite TEXT NOT NULL REFERENCES suites(name),
            adapter_json TEXT NOT NULL,
            adapter_sha256 TEXT NOT NULL,
            dataset_sha256 TEXT NOT NULL,
            evaluator TEXT NOT NULL,
            repetitions INTEGER NOT NULL,
            seed INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            completed_at TEXT,
            status TEXT NOT NULL CHECK(status IN ('running', 'completed', 'failed')),
            error TEXT,
            git_commit TEXT,
            git_branch TEXT,
            git_dirty INTEGER
        );
        CREATE TABLE IF NOT EXISTS attempts(
            run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
            repetition INTEGER NOT NULL,
            case_id TEXT NOT NULL,
            output_text TEXT,
            passed INTEGER,
            score REAL,
            duration_ms REAL NOT NULL,
            error TEXT,
            response_metadata_json TEXT NOT NULL,
            exit_code INTEGER,
            stderr_text TEXT,
            stdout_text TEXT,
            stdin_json TEXT,
            PRIMARY KEY(run_id, repetition, case_id)
        );
        CREATE TABLE IF NOT EXISTS dataset_snapshots(
            dataset_sha256 TEXT PRIMARY KEY,
            cases_json TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS benchmarks(
            name TEXT PRIMARY KEY,
            suite TEXT NOT NULL REFERENCES suites(name),
            visibility TEXT NOT NULL CHECK(visibility IN ('private', 'shared', 'public')),
            description TEXT NOT NULL,
            registered_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS judgements(
            run_id TEXT NOT NULL,
            repetition INTEGER NOT NULL,
            case_id TEXT NOT NULL,
            judge_sha256 TEXT NOT NULL,
            score REAL,
            error TEXT,
            details_json TEXT NOT NULL,
            judged_at TEXT NOT NULL,
            PRIMARY KEY(run_id, repetition, case_id, judge_sha256)
        );
        CREATE INDEX IF NOT EXISTS attempts_by_run ON attempts(run_id);
        """
    )
    _ensure_columns(
        conn,
        "runs",
        {"git_commit": "TEXT", "git_branch": "TEXT", "git_dirty": "INTEGER"},
    )
    _ensure_columns(
        conn,
        "attempts",
        {"exit_code": "INTEGER", "stderr_text": "TEXT", "stdout_text": "TEXT", "stdin_json": "TEXT"},
    )
    conn.commit()


def load_cases(conn: sqlite3.Connection, suite: str) -> list[dict[str, Any]]:
    return [
        {
            "case_id": r["case_id"],
            "input": r["input_text"],
            "expected": r["expected_text"],
            "metadata": json.loads(r["metadata_json"]),
        }
        for r in conn.execute("SELECT * FROM cases WHERE suite=? ORDER BY case_id", (suite,))
    ]


def load_adapter(file_path: Path, default_timeout: float) -> dict[str, Any]:
    try:
        cfg = parse_obj(file_path.read_text(encoding="utf-8"), str(file_path))
    except OSError as exc:
        fail(f"cannot read adapter: {exc}")
    cmd = cfg.get("command")
    if not isinstance(cmd, list) or not cmd or not all(isinstance(x, str) and x for x in cmd):
        fail("adapter.command must be a non-empty string array")
    cfg.setdefault("timeout_seconds", default_timeout)
    cfg.setdefault("environment", {})
    timeout = cfg["timeout_seconds"]
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or timeout <= 0:
        fail("adapter.timeout_seconds must be positive")
    env = cfg["environment"]
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        fail("adapter.environment must map strings to strings")
    result: dict[str, Any] = {"command": cmd, "timeout_seconds": timeout, "environment": env}
    if "strict_stderr" in cfg:
        result["strict_stderr"] = bool(cfg["strict_stderr"])
    if "require_zero_exit" in cfg:
        result["require_zero_exit"] = bool(cfg["require_zero_exit"])
    return result


def invoke(
    adapter: dict[str, Any],
    request: dict[str, Any],
    *,
    timeout_override: float | None = None,
    strict_stderr: bool = False,
    require_zero_exit: bool = True,
) -> dict[str, Any]:
    """Execute *adapter* subprocess with JSON stdin and return output, traces, and errors."""
    started = time.perf_counter()
    env = os.environ.copy()
    env.update(adapter["environment"])
    stdin_payload = canon(request)
    timeout = float(timeout_override) if timeout_override is not None else float(adapter["timeout_seconds"])

    try:
        proc = subprocess.run(
            adapter["command"],
            input=stdin_payload + "\n",
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
    except FileNotFoundError:
        return {
            "output": None,
            "metadata": {},
            "error": f"adapter executable not found: {adapter['command'][0]}",
            "duration_ms": (time.perf_counter() - started) * 1000,
            "exit_code": None,
            "stderr": "",
            "stdout": "",
            "stdin": stdin_payload,
        }
    except subprocess.TimeoutExpired as exc:
        return {
            "output": None,
            "metadata": {},
            "error": f"adapter timed out after {timeout} seconds",
            "duration_ms": (time.perf_counter() - started) * 1000,
            "exit_code": None,
            "stderr": (exc.stderr or "") if isinstance(exc.stderr, str) else "",
            "stdout": (exc.stdout or "") if isinstance(exc.stdout, str) else "",
            "stdin": stdin_payload,
        }

    ms = (time.perf_counter() - started) * 1000
    stderr_txt = proc.stderr or ""
    stdout_txt = proc.stdout or ""

    if require_zero_exit and proc.returncode != 0:
        return {
            "output": None,
            "metadata": {},
            "error": f"adapter exited {proc.returncode}: {stderr_txt.strip() or 'no stderr'}",
            "duration_ms": ms,
            "exit_code": proc.returncode,
            "stderr": stderr_txt,
            "stdout": stdout_txt,
            "stdin": stdin_payload,
        }

    if strict_stderr and stderr_txt.strip():
        return {
            "output": None,
            "metadata": {},
            "error": f"adapter produced non-empty stderr: {stderr_txt.strip()[:240]}",
            "duration_ms": ms,
            "exit_code": proc.returncode,
            "stderr": stderr_txt,
            "stdout": stdout_txt,
            "stdin": stdin_payload,
        }

    try:
        response = json.loads(stdout_txt)
    except json.JSONDecodeError:
        return {
            "output": None,
            "metadata": {},
            "error": "adapter returned invalid JSON",
            "duration_ms": ms,
            "exit_code": proc.returncode,
            "stderr": stderr_txt,
            "stdout": stdout_txt,
            "stdin": stdin_payload,
        }

    if not isinstance(response, dict) or not isinstance(response.get("output"), str):
        return {
            "output": None,
            "metadata": {},
            "error": "adapter response must be an object with an output string",
            "duration_ms": ms,
            "exit_code": proc.returncode,
            "stderr": stderr_txt,
            "stdout": stdout_txt,
            "stdin": stdin_payload,
        }

    output = response.pop("output")
    return {
        "output": output,
        "metadata": response,
        "error": None,
        "duration_ms": ms,
        "exit_code": proc.returncode,
        "stderr": stderr_txt,
        "stdout": stdout_txt,
        "stdin": stdin_payload,
    }


def _build_judge_fn(judge_adapter: dict[str, Any], run_id: str, repetition: list[int]):
    """Return a callable compatible with EvaluationRouter's judge_fn contract."""

    def _judge(task: dict[str, Any], output: str, det_result: Any, reason: str) -> dict[str, Any]:
        payload = {
            "run_id": run_id,
            "repetition": repetition[0],
            "case_id": task.get("task_id", ""),
            "input": task.get("input", ""),
            "output": output,
            "expected": task.get("reference_answer", ""),
            "category": task.get("category", "unspecified"),
            "reason": reason,
            "deterministic": {
                "score": det_result.score,
                "passed": det_result.passed,
                "rationale": det_result.rationale,
            },
        }
        inv = invoke(judge_adapter, payload)
        details = inv["metadata"]
        error = inv["error"]
        score = None
        if not error:
            try:
                score = float(details.get("score"))
            except (TypeError, ValueError):
                error = "judge response metadata must contain numeric score"
            if score is not None and not 0 <= score <= 1:
                error = "judge score must be between 0 and 1"
                score = None
        return {"score": score, "error": error, "details": details}

    return _judge


def _resolve_judge_adapter(args: argparse.Namespace, config: dict[str, Any], default_timeout: float) -> dict[str, Any] | None:
    judge_cfg = config.get("judge") or {}
    spec = getattr(args, "judge", None)
    if spec is None:
        spec = judge_cfg.get("adapter")
    if not spec:
        return None
    spec_str = str(spec)
    config_path: Path = getattr(args, "config", DEFAULT_CONFIG_PATH)
    if spec_str.lower() == "builtin":
        judge_script = Path(__file__).resolve().parent / "llm_judge.py"
        return {
            "command": [sys.executable, str(judge_script), "--config", str(config_path)],
            "timeout_seconds": float(judge_cfg.get("timeout_seconds", default_timeout)),
            "environment": {},
        }
    return load_adapter(resolve_path(spec_str, config_path.parent), default_timeout)


def command_init(args: argparse.Namespace) -> None:
    include_examples = not getattr(args, "no_examples", False)
    scaffold = ensure_project_files(config_path=args.config, include_examples=include_examples)
    config = scaffold["config"]
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)

    docker_cfg = config.get("docker", {})
    docker_status: dict[str, Any] = {"available": False, "running": False, "action": "skipped", "error": None}
    should_launch = bool(docker_cfg.get("launch_on_init", True)) and not getattr(args, "skip_docker", False)
    if should_launch:
        docker_status = launch_sandbox(
            docker_cfg,
            base_dir=scaffold["config_path"].parent,
            build=not getattr(args, "no_docker_build", False),
        )
        if docker_cfg.get("require_docker", False) and not docker_status.get("running"):
            fail(f"docker sandbox failed to launch: {docker_status.get('error')}")

    emit(
        {
            "ok": True,
            "database": str(db_path.resolve()),
            "config": str(scaffold["config_path"].resolve()),
            "config_created": scaffold["config_created"],
            "dockerfile": str(scaffold["dockerfile_path"].resolve()),
            "dockerfile_created": scaffold["dockerfile_created"],
            "examples_created": scaffold["examples_created"],
            "sample_dataset": str(scaffold["sample_dataset_path"]),
            "mock_agent": str(scaffold["mock_agent_path"]),
            "mock_adapter": str(scaffold["mock_adapter_path"]),
            "next_steps": [
                f"python trajecta_eval.py import-dataset --suite sample --file {scaffold['sample_dataset_path']}",
                f"python trajecta_eval.py run --suite sample --adapter {scaffold['mock_adapter_path']} --run-id demo-1",
                "python trajecta_eval.py report --run-id demo-1 --output reports/demo-1.html",
            ],
            "docker": docker_status,
        }
    )


def _do_import(db_path: Path, suite: str, file_path: Path, replace: bool = False) -> dict[str, Any]:
    dataset = JsonlDataset(file_path)
    try:
        records = list(dataset.load())
    except OSError as exc:
        fail(f"cannot read dataset: {exc}")
    except (json.JSONDecodeError, ValueError) as exc:
        fail(f"invalid dataset {file_path}: {exc}")

    data = [
        {
            "case_id": rec.task_id,
            "input": rec.input,
            "expected": rec.reference_answer,
            "metadata": {"category": rec.category, **rec.metadata},
        }
        for rec in records
    ]

    with db(db_path) as conn:
        init_schema(conn)
        exists = conn.execute("SELECT 1 FROM suites WHERE name=?", (suite,)).fetchone()
        if exists and not replace:
            fail(f"suite already exists: {suite}; use --replace")
        conn.execute("INSERT OR IGNORE INTO suites VALUES(?,?)", (suite, now()))
        if replace:
            conn.execute("DELETE FROM cases WHERE suite=?", (suite,))
        conn.executemany(
            "INSERT INTO cases VALUES(?,?,?,?,?,?)",
            [(suite, x["case_id"], x["input"], x["expected"], canon(x["metadata"]), now()) for x in data],
        )
        conn.commit()
    return {"ok": True, "suite": suite, "cases": len(data), "dataset_sha256": sha(data)}


def command_import(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    emit(_do_import(db_path, args.suite, args.file, replace=bool(args.replace)))


def _do_run(
    *,
    config: dict[str, Any],
    config_path: Path,
    db_path: Path,
    suite: str,
    adapter_path: Path,
    repetitions: int | None = None,
    seed: int | None = None,
    run_id: str | None = None,
    judge_adapter: dict[str, Any] | None = None,
    strict_stderr: bool = False,
    fail_fast: bool = False,
) -> tuple[bool, str, dict[str, Any]]:
    run_cfg = config.get("run", {})
    adapter_cfg = config.get("adapter", {})
    min_reps = int(run_cfg.get("min_repetitions", 10))
    max_reps = int(run_cfg.get("max_repetitions", 50))
    reps = repetitions if repetitions is not None else int(run_cfg.get("default_repetitions", min_reps))
    if not min_reps <= reps <= max_reps:
        fail(f"--repetitions must be between {min_reps} and {max_reps}")

    actual_seed = seed if seed is not None else int(run_cfg.get("default_seed", 0))
    default_timeout = float(adapter_cfg.get("default_timeout_seconds", 60))
    adapter = load_adapter(adapter_path, default_timeout)

    use_strict_stderr = bool(
        strict_stderr
        or adapter.get("strict_stderr", False)
        or adapter_cfg.get("require_clean_stderr", False)
    )
    require_zero_exit = bool(adapter.get("require_zero_exit", adapter_cfg.get("require_zero_exit", True)))

    judge_hash = sha(judge_adapter) if judge_adapter is not None else None

    git_meta = capture_git_metadata(config_path.parent if config_path.parent.exists() else None)
    git_dirty_int = None if git_meta["dirty"] is None else int(bool(git_meta["dirty"]))

    with db(db_path) as conn:
        init_schema(conn)
        data = load_cases(conn, suite)
        if not data:
            fail(f"suite has no cases: {suite}")

        actual_run_id = run_id or str(uuid.uuid4())
        current_rep = [0]
        judge_fn = _build_judge_fn(judge_adapter, actual_run_id, current_rep) if judge_adapter is not None else None
        coding_executor = DockerCodingExecutor(config.get("docker", {}))
        router = EvaluationRouter(config, judge_fn=judge_fn, coding_executor=coding_executor)

        resolved_evaluators = {
            router.resolve_mode(
                {
                    "task_id": c["case_id"],
                    "category": (c["metadata"] or {}).get("category", "unspecified"),
                    "input": c["input"],
                    "reference_answer": c["expected"],
                    "metadata": c["metadata"],
                }
            )[1]
            for c in data
        }
        run_evaluator = next(iter(resolved_evaluators)) if len(resolved_evaluators) == 1 else "routed"

        dataset_hash = sha(data)
        conn.execute("INSERT OR IGNORE INTO dataset_snapshots VALUES(?,?,?)", (dataset_hash, canon(data), now()))
        try:
            conn.execute(
                "INSERT INTO runs(run_id,suite,adapter_json,adapter_sha256,dataset_sha256,evaluator,repetitions,"
                "seed,started_at,status,git_commit,git_branch,git_dirty) VALUES(?,?,?,?,?,?,?,?,?,'running',?,?,?)",
                (
                    actual_run_id,
                    suite,
                    canon(adapter),
                    sha(adapter),
                    dataset_hash,
                    run_evaluator,
                    reps,
                    actual_seed,
                    now(),
                    git_meta["commit"],
                    git_meta["branch"],
                    git_dirty_int,
                ),
            )
        except sqlite3.IntegrityError:
            fail(f"run id already exists: {actual_run_id}")
        conn.commit()

        stopped = False
        for rep in range(reps):
            current_rep[0] = rep
            for case in data:
                case_timeout = (case["metadata"] or {}).get("timeout_seconds")
                inv = invoke(
                    adapter,
                    {
                        "case_id": case["case_id"],
                        "input": case["input"],
                        "metadata": case["metadata"],
                        "run_id": actual_run_id,
                        "repetition": rep,
                        "seed": actual_seed,
                    },
                    timeout_override=float(case_timeout) if case_timeout is not None else None,
                    strict_stderr=use_strict_stderr,
                    require_zero_exit=require_zero_exit,
                )
                output = inv["output"]
                meta = inv["metadata"]
                error = inv["error"]
                ms = inv["duration_ms"]

                if error:
                    passed_val = None
                    score_val = None
                else:
                    task = {
                        "task_id": case["case_id"],
                        "category": (case["metadata"] or {}).get("category", "unspecified"),
                        "input": case["input"],
                        "reference_answer": case["expected"],
                        "metadata": case["metadata"],
                    }
                    eval_res = router.evaluate(task, output or "")
                    passed_flag = eval_res.get("passed")
                    passed_val = None if passed_flag is None else int(bool(passed_flag))
                    score_val = eval_res.get("score")
                    meta = {
                        **meta,
                        "evaluation": eval_res.get("metadata", {}),
                        "rationale": eval_res.get("rationale", ""),
                    }
                    judge_info = (eval_res.get("metadata") or {}).get("judge")
                    if judge_info is not None and judge_hash is not None:
                        conn.execute(
                            "INSERT OR REPLACE INTO judgements VALUES(?,?,?,?,?,?,?,?)",
                            (
                                actual_run_id,
                                rep,
                                case["case_id"],
                                judge_hash,
                                judge_info.get("score"),
                                judge_info.get("error"),
                                canon(judge_info.get("details", {})),
                                now(),
                            ),
                        )

                conn.execute(
                    "INSERT INTO attempts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        actual_run_id,
                        rep,
                        case["case_id"],
                        output,
                        passed_val,
                        score_val,
                        ms,
                        error,
                        canon(meta),
                        inv["exit_code"],
                        inv["stderr"],
                        inv["stdout"],
                        inv["stdin"],
                    ),
                )
                conn.commit()
                if error and fail_fast:
                    stopped = True
                    break
            if stopped:
                break

        conn.execute(
            "UPDATE runs SET status=?,completed_at=?,error=? WHERE run_id=?",
            ("failed" if stopped else "completed", now(), "stopped after adapter failure" if stopped else None, actual_run_id),
        )
        conn.commit()

    report = build_report(db_path, actual_run_id, config=config)
    return (not stopped), actual_run_id, report


def command_run(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    default_timeout = float(config.get("adapter", {}).get("default_timeout_seconds", 60))
    judge_adapter = _resolve_judge_adapter(args, config, default_timeout)
    ok, run_id, report = _do_run(
        config=config,
        config_path=args.config,
        db_path=db_path,
        suite=args.suite,
        adapter_path=args.adapter,
        repetitions=args.repetitions,
        seed=args.seed,
        run_id=args.run_id,
        judge_adapter=judge_adapter,
        strict_stderr=bool(getattr(args, "strict_stderr", False)),
        fail_fast=bool(args.fail_fast),
    )
    emit({"ok": ok, "run_id": run_id, "report": report["summary"]})


def build_report(database: Path, run_id: str, config: dict[str, Any] | None = None) -> dict[str, Any]:
    with db(database) as conn:
        init_schema(conn)
        run_row = conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if run_row is None:
            fail(f"unknown run: {run_id}")
        attempts = [dict(x) for x in conn.execute("SELECT * FROM attempts WHERE run_id=? ORDER BY repetition,case_id", (run_id,))]
        judgements = [dict(x) for x in conn.execute("SELECT * FROM judgements WHERE run_id=? ORDER BY repetition,case_id", (run_id,))]
        case_count = conn.execute("SELECT COUNT(*) FROM cases WHERE suite=?", (run_row["suite"],)).fetchone()[0]

    eval_cfg = (config or {}).get("evaluation", {})
    k_values = eval_cfg.get("stability_k_values", [1, 3, 5, 10])
    flaky_band = tuple(eval_cfg.get("flakiness_band", [0.4, 0.6]))
    stability = compute_stability(attempts, k_values=k_values, flakiness_band=flaky_band)

    scores = [float(x["score"]) for x in attempts if x["score"] is not None]
    judge_scores = [float(x["score"]) for x in judgements if x["score"] is not None]
    durations = [float(x["duration_ms"]) for x in attempts]
    per_rep = []
    for rep in range(run_row["repetitions"]):
        group = [x for x in attempts if x["repetition"] == rep]
        per_rep.append(
            {
                "repetition": rep,
                "attempts": len(group),
                "failures": sum(x["error"] is not None for x in group),
                "score": stats([float(x["score"]) for x in group if x["score"] is not None]),
                "duration_ms": stats([float(x["duration_ms"]) for x in group]),
            }
        )

    run_dict = {k: run_row[k] for k in run_row.keys() if k != "adapter_json"}
    run_dict["git"] = {
        "commit": run_dict.get("git_commit"),
        "branch": run_dict.get("git_branch"),
        "dirty": None if run_dict.get("git_dirty") is None else bool(run_dict.get("git_dirty")),
    }

    return {
        "schema_version": 1,
        "run": run_dict,
        "adapter": json.loads(run_row["adapter_json"]),
        "summary": {
            "expected_attempts": run_row["repetitions"] * case_count,
            "attempts": len(attempts),
            "adapter_failures": sum(x["error"] is not None for x in attempts),
            "score": stats(scores),
            "duration_ms": stats(durations),
            "pass_at_k": stability["pass_at_k"],
            "pass_pow_k": stability["pass_pow_k"],
            "flaky_cases": stability["flaky_cases"],
            "judgements": len(judgements),
            "judge_score": stats(judge_scores),
        },
        "per_case": stability["per_case"],
        "per_repetition": per_rep,
        "attempts": attempts,
    }


def command_report(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    report = build_report(db_path, args.run_id, config=config)

    fmt = getattr(args, "format", "auto")
    if fmt == "auto":
        is_html = bool(args.output and args.output.suffix.lower() in (".html", ".htm"))
    else:
        is_html = fmt == "html"

    text = render_run_report_html(report) if is_html else (json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
        emit({"ok": True, "run_id": args.run_id, "format": "html" if is_html else "json", "report_file": str(args.output.resolve())})
    else:
        print(text, end="")


def category(attempt: dict[str, Any]) -> str:
    if attempt["passed"] == 1:
        return "passed"
    error = attempt["error"] or ""
    if "timed out" in error:
        return "timeout"
    if "executable not found" in error:
        return "adapter_not_found"
    if "non-empty stderr" in error:
        return "dirty_stderr"
    if "invalid JSON" in error or "output string" in error:
        return "invalid_adapter_response"
    if "adapter exited" in error:
        return "adapter_crash"
    if error:
        return "adapter_error"
    return "incorrect_answer"


def _compute_comparison(
    conn: sqlite3.Connection,
    baseline_id: str,
    candidate_id: str,
    config: dict[str, Any],
) -> dict[str, Any]:
    left = conn.execute("SELECT * FROM runs WHERE run_id=?", (baseline_id,)).fetchone()
    right = conn.execute("SELECT * FROM runs WHERE run_id=?", (candidate_id,)).fetchone()
    if left is None or right is None:
        fail("both baseline and candidate must be existing run IDs")
    if left["suite"] != right["suite"]:
        fail("runs use different suites and cannot be paired")
    if left["dataset_sha256"] != right["dataset_sha256"]:
        fail("runs use different dataset versions and cannot be paired")

    def fetch(run_id: str) -> dict[tuple[int, str], dict[str, Any]]:
        return {
            (r["repetition"], r["case_id"]): dict(r)
            for r in conn.execute("SELECT * FROM attempts WHERE run_id=?", (run_id,))
        }

    base, cand = fetch(baseline_id), fetch(candidate_id)
    keys = sorted(set(base) | set(cand))
    changes = []
    transition: dict[str, int] = {}

    for key in keys:
        before, after = base.get(key), cand.get(key)
        bcat = category(before) if before else "missing"
        acat = category(after) if after else "missing"
        bscore = None if not before else before["score"]
        ascore = None if not after else after["score"]
        bpass = None if not before else before.get("passed")
        apass = None if not after else after.get("passed")
        bdur = None if not before else before.get("duration_ms")
        adur = None if not after else after.get("duration_ms")
        bexit = None if not before else before.get("exit_code")
        aexit = None if not after else after.get("exit_code")

        if bscore is None or ascore is None:
            direction = "inconclusive"
        elif ascore > bscore:
            direction = "improved"
        elif ascore < bscore:
            direction = "regressed"
        else:
            direction = "unchanged"

        flip = None
        if bpass == 1 and apass != 1:
            flip = "PASS -> FAIL"
        elif bpass != 1 and apass == 1:
            flip = "FAIL -> PASS"

        pair = f"{bcat} -> {acat}"
        transition[pair] = transition.get(pair, 0) + 1
        if direction != "unchanged" or bcat != acat or flip is not None:
            changes.append(
                {
                    "repetition": key[0],
                    "case_id": key[1],
                    "direction": direction,
                    "flip": flip,
                    "duration_delta_ms": None if bdur is None or adur is None else adur - bdur,
                    "baseline": {
                        "score": bscore,
                        "passed": bpass,
                        "category": bcat,
                        "duration_ms": bdur,
                        "exit_code": bexit,
                    },
                    "candidate": {
                        "score": ascore,
                        "passed": apass,
                        "category": acat,
                        "duration_ms": adur,
                        "exit_code": aexit,
                        "stdin_json": after.get("stdin_json") if after else None,
                        "stdout_text": after.get("stdout_text") if after else None,
                        "stderr_text": after.get("stderr_text") if after else None,
                        "error": after.get("error") if after else None,
                    },
                }
            )

    def mean_score(run: dict[tuple[int, str], dict[str, Any]]) -> float | None:
        return stats([float(x["score"]) for x in run.values() if x["score"] is not None])["mean"]

    def latency_stats(run: dict[tuple[int, str], dict[str, Any]]) -> dict[str, Any]:
        return stats([float(x["duration_ms"]) for x in run.values() if x.get("duration_ms") is not None])

    def failure_rate(run: dict[tuple[int, str], dict[str, Any]]) -> float:
        return (sum(1 for x in run.values() if x["error"] is not None) / len(run)) if run else 0.0

    b_mean, c_mean = mean_score(base), mean_score(cand)
    b_fail, c_fail = failure_rate(base), failure_rate(cand)
    b_lat, c_lat = latency_stats(base), latency_stats(cand)
    b_p95, c_p95 = b_lat["p95"], c_lat["p95"]
    p95_delta_pct = None
    if b_p95 is not None and c_p95 is not None and b_p95 > 0:
        p95_delta_pct = ((c_p95 - b_p95) / b_p95) * 100.0

    return {
        "ok": True,
        "baseline": baseline_id,
        "candidate": candidate_id,
        "suite": left["suite"],
        "dataset_sha256": left["dataset_sha256"],
        "baseline_git": {"commit": left["git_commit"], "branch": left["git_branch"], "dirty": left["git_dirty"]},
        "candidate_git": {"commit": right["git_commit"], "branch": right["git_branch"], "dirty": right["git_dirty"]},
        "baseline_score": b_mean,
        "candidate_score": c_mean,
        "score_delta": None if b_mean is None or c_mean is None else c_mean - b_mean,
        "baseline_failure_rate": b_fail,
        "candidate_failure_rate": c_fail,
        "failure_rate_delta": c_fail - b_fail,
        "baseline_p50_ms": b_lat["p50"],
        "candidate_p50_ms": c_lat["p50"],
        "baseline_p95_ms": b_p95,
        "candidate_p95_ms": c_p95,
        "latency_p95_delta_pct": p95_delta_pct,
        "paired_attempts": len(keys),
        "failure_transitions": transition,
        "changes": changes,
    }


def command_compare(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        result = _compute_comparison(conn, args.baseline, args.candidate, config)

    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        emit(
            {
                "ok": True,
                "comparison_file": str(args.output.resolve()),
                "score_delta": result["score_delta"],
                "latency_p95_delta_pct": result["latency_p95_delta_pct"],
                "changed_attempts": len(result["changes"]),
            }
        )
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


def _trunc(text: str | None, limit: int) -> str:
    if not text:
        return ""
    clean = text.strip()
    if len(clean) <= limit:
        return clean
    return clean[:limit] + "...[truncated]"


def _format_diff_text(run_a: str, run_b: str, comp: dict[str, Any], limit: int = 400) -> str:
    regressions = [c for c in comp["changes"] if c.get("flip") == "PASS -> FAIL" or c["direction"] == "regressed"]
    fixes = [c for c in comp["changes"] if c.get("flip") == "FAIL -> PASS" or c["direction"] == "improved"]

    lines = [
        f"Trajecta Diff: {run_a} -> {run_b} (suite: {comp['suite']})",
        f"Score: {comp['baseline_score']} -> {comp['candidate_score']} (delta={comp['score_delta']})",
        f"Latency p95: {comp['baseline_p95_ms']} ms -> {comp['candidate_p95_ms']} ms "
        f"(delta_pct={comp['latency_p95_delta_pct']})",
        f"Regressions (PASS -> FAIL / regressed): {len(regressions)} | Fixes (FAIL -> PASS / improved): {len(fixes)}",
        "",
    ]
    if regressions:
        lines.append("=== REGRESSIONS (PASS -> FAIL) ===")
        for item in regressions:
            b, c = item["baseline"], item["candidate"]
            lines.append(
                f"[rep {item['repetition']}] {item['case_id']} | {item.get('flip') or item['direction']} | "
                f"exit {b.get('exit_code')} -> {c.get('exit_code')} | "
                f"latency {b.get('duration_ms'):.1f}ms -> {c.get('duration_ms'):.1f}ms"
                if b.get("duration_ms") is not None and c.get("duration_ms") is not None
                else f"[rep {item['repetition']}] {item['case_id']} | {item.get('flip') or item['direction']}"
            )
            lines.append(f"  stdin : {c.get('stdin_json') or '(not recorded)'}")
            lines.append(f"  stdout: {_trunc(c.get('stdout_text'), limit)}")
            if c.get("stderr_text") or c.get("error"):
                lines.append(f"  stderr: {_trunc(c.get('stderr_text') or c.get('error'), limit)}")
        lines.append("")

    if fixes:
        lines.append("=== FIXES (FAIL -> PASS) ===")
        for item in fixes:
            b, c = item["baseline"], item["candidate"]
            lines.append(
                f"[rep {item['repetition']}] {item['case_id']} | {item.get('flip') or item['direction']} | "
                f"exit {b.get('exit_code')} -> {c.get('exit_code')}"
            )
        lines.append("")

    if not regressions and not fixes:
        lines.append("No PASS/FAIL flips or score regressions detected.")

    return "\n".join(lines)


def command_diff(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        comp = _compute_comparison(conn, args.run_a, args.run_b, config)

    if getattr(args, "json", False):
        print(json.dumps(comp, ensure_ascii=False, indent=2, sort_keys=True))
        return

    print(_format_diff_text(args.run_a, args.run_b, comp, limit=int(getattr(args, "max_trace_chars", 400))))


def command_describe(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    emit(build_agent_manifest(config))


def command_setup_ci(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    run_cfg = config.get("run", {})
    gate_cfg = config.get("ci_gate", {})
    reps = args.repetitions if args.repetitions is not None else int(run_cfg.get("default_repetitions", 10))
    max_reg = args.max_regression if args.max_regression is not None else float(gate_cfg.get("max_regression", 0.0))
    cfg_p95 = gate_cfg.get("max_p95_latency_increase_pct")
    max_p95 = (
        args.max_p95_latency_increase_pct
        if args.max_p95_latency_increase_pct is not None
        else (None if cfg_p95 is None else float(cfg_p95))
    )

    written: list[str] = []
    providers = ["github", "gitlab", "shell"] if args.provider == "all" else [args.provider]
    for prov in providers:
        out_path = args.output if (len(providers) == 1 and args.output is not None) else None
        written_path = write_ci_template(
            prov,
            output_path=out_path,
            suite=args.suite,
            dataset=args.dataset,
            baseline_adapter=args.baseline_adapter,
            candidate_adapter=args.candidate_adapter,
            repetitions=reps,
            config_path=str(args.config),
            strict_stderr=not args.no_strict_stderr,
            skip_docker=not args.with_docker,
            max_regression=max_reg,
            max_p95_latency_increase_pct=max_p95,
        )
        written.append(str(written_path.resolve()))
    emit({"ok": True, "provider": args.provider, "files": written})


def command_ci(args: argparse.Namespace) -> None:
    scaffold = ensure_project_files(config_path=args.config, include_examples=False)
    config = scaffold["config"]
    db_path = resolve_db_path(args, config)

    docker_cfg = config.get("docker", {})
    if bool(docker_cfg.get("launch_on_init", True)) and not args.skip_docker:
        docker_status = launch_sandbox(docker_cfg, base_dir=args.config.parent, build=True)
        if docker_cfg.get("require_docker", False) and not docker_status.get("running"):
            fail(f"docker sandbox failed to launch: {docker_status.get('error')}")

    with db(db_path) as conn:
        init_schema(conn)

    if args.dataset is not None:
        _do_import(db_path, args.suite, args.dataset, replace=True)

    default_timeout = float(config.get("adapter", {}).get("default_timeout_seconds", 60))
    judge_adapter = _resolve_judge_adapter(args, config, default_timeout)
    baseline_id = args.baseline_run_id or f"ci-base-{uuid.uuid4().hex[:8]}"
    candidate_id = args.candidate_run_id or f"ci-cand-{uuid.uuid4().hex[:8]}"

    baseline_report = None
    if args.baseline_adapter is not None:
        _, baseline_id, baseline_report = _do_run(
            config=config,
            config_path=args.config,
            db_path=db_path,
            suite=args.suite,
            adapter_path=args.baseline_adapter,
            repetitions=args.repetitions,
            seed=args.seed,
            run_id=baseline_id,
            judge_adapter=judge_adapter,
            strict_stderr=bool(args.strict_stderr),
            fail_fast=bool(args.fail_fast),
        )
    elif args.baseline_run_id is None:
        fail("provide either --baseline-adapter or --baseline-run-id")

    _, candidate_id, candidate_report = _do_run(
        config=config,
        config_path=args.config,
        db_path=db_path,
        suite=args.suite,
        adapter_path=args.candidate_adapter,
        repetitions=args.repetitions,
        seed=args.seed,
        run_id=candidate_id,
        judge_adapter=judge_adapter,
        strict_stderr=bool(args.strict_stderr),
        fail_fast=bool(args.fail_fast),
    )

    out_dir: Path = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    cand_html = out_dir / "candidate.html"
    cand_json = out_dir / "candidate.json"
    cand_html.write_text(render_run_report_html(candidate_report), encoding="utf-8")
    cand_json.write_text(json.dumps(candidate_report, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if baseline_report is not None:
        (out_dir / "baseline.html").write_text(render_run_report_html(baseline_report), encoding="utf-8")

    with db(db_path) as conn:
        comp = _compute_comparison(conn, baseline_id, candidate_id, config)
        runs = [
            dict(x)
            for x in conn.execute(
                "SELECT run_id,suite,evaluator,status,started_at,completed_at,repetitions,"
                "dataset_sha256,git_commit,git_branch,git_dirty FROM runs ORDER BY started_at DESC"
            )
        ]

    comp_path = out_dir / "compare.json"
    comp_path.write_text(json.dumps(comp, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    dash_path = out_dir / "dashboard.html"
    dash_path.write_text(render_dashboard_html(runs), encoding="utf-8")

    gate_cfg = config.get("ci_gate", {})
    max_regression = args.max_regression if args.max_regression is not None else float(gate_cfg.get("max_regression", 0.0))
    max_fail_inc = (
        args.max_failure_rate_increase
        if args.max_failure_rate_increase is not None
        else float(gate_cfg.get("max_failure_rate_increase", 0.0))
    )
    if args.skip_latency_gate:
        max_p95_pct = None
    elif args.max_p95_latency_increase_pct is not None:
        max_p95_pct = args.max_p95_latency_increase_pct
    else:
        cfg_p95 = gate_cfg.get("max_p95_latency_increase_pct")
        max_p95_pct = None if cfg_p95 is None else float(cfg_p95)

    code, message = evaluate_ci_gate(
        comp,
        max_regression=max_regression,
        max_failure_rate_increase=max_fail_inc,
        max_p95_latency_increase_pct=max_p95_pct,
    )

    if code != 0:
        print(_format_diff_text(baseline_id, candidate_id, comp), file=sys.stderr)
        print(message, file=sys.stderr)

    emit(
        {
            "ok": code == 0,
            "gate_exit_code": code,
            "gate_message": message,
            "baseline_run_id": baseline_id,
            "candidate_run_id": candidate_id,
            "score_delta": comp["score_delta"],
            "latency_p95_delta_pct": comp["latency_p95_delta_pct"],
            "artifacts": {
                "candidate_html": str(cand_html.resolve()),
                "candidate_json": str(cand_json.resolve()),
                "comparison_json": str(comp_path.resolve()),
                "dashboard_html": str(dash_path.resolve()),
            },
        }
    )
    if code != 0:
        raise SystemExit(code)


def command_dashboard(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        runs = [
            dict(x)
            for x in conn.execute(
                "SELECT run_id,suite,evaluator,status,started_at,completed_at,repetitions,"
                "dataset_sha256,git_commit,git_branch,git_dirty FROM runs ORDER BY started_at DESC"
            )
        ]
    body = render_dashboard_html(runs)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(body, encoding="utf-8")
    emit({"ok": True, "dashboard_file": str(args.output.resolve()), "runs": len(runs)})


def command_register_benchmark(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        if not conn.execute("SELECT 1 FROM suites WHERE name=?", (args.suite,)).fetchone():
            fail(f"unknown suite: {args.suite}")
        try:
            conn.execute(
                "INSERT INTO benchmarks VALUES(?,?,?,?,?)",
                (args.name, args.suite, args.visibility, args.description, now()),
            )
        except sqlite3.IntegrityError:
            fail(f"benchmark already exists: {args.name}")
        conn.commit()
    emit({"ok": True, "name": args.name, "suite": args.suite, "visibility": args.visibility})


def command_benchmarks(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        rows = [dict(x) for x in conn.execute("SELECT * FROM benchmarks ORDER BY name")]
    emit({"ok": True, "benchmarks": rows})


def command_trajectory(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        rows = [
            dict(x)
            for x in conn.execute(
                "SELECT repetition,case_id,output_text,error,exit_code,stderr_text,stdin_json,response_metadata_json "
                "FROM attempts WHERE run_id=? ORDER BY repetition,case_id",
                (args.run_id,),
            )
        ]
    for row in rows:
        row["response_metadata"] = json.loads(row.pop("response_metadata_json"))
    emit({"ok": True, "run_id": args.run_id, "trajectory": rows})


def command_judge(args: argparse.Namespace) -> None:
    config = load_config(args.config)
    default_timeout = float(config.get("adapter", {}).get("default_timeout_seconds", 60))
    judge = _resolve_judge_adapter(args, config, default_timeout)
    if judge is None:
        fail("no --judge adapter provided (pass --judge builtin or path, or set judge.adapter in config)")

    db_path = resolve_db_path(args, config)
    with db(db_path) as conn:
        init_schema(conn)
        run_row = conn.execute("SELECT suite FROM runs WHERE run_id=?", (args.run_id,)).fetchone()
        if run_row is None:
            fail(f"unknown run: {args.run_id}")
        case_map = {x["case_id"]: x for x in load_cases(conn, run_row["suite"])}
        attempts = [
            dict(x) for x in conn.execute("SELECT * FROM attempts WHERE run_id=? AND output_text IS NOT NULL", (args.run_id,))
        ]
        judged = 0
        failures = 0
        judge_hash = sha(judge)
        for item in attempts:
            case = case_map[item["case_id"]]
            inv = invoke(
                judge,
                {
                    "run_id": args.run_id,
                    "repetition": item["repetition"],
                    "case_id": item["case_id"],
                    "input": case["input"],
                    "output": item["output_text"],
                    "expected": case["expected"],
                    "category": (case["metadata"] or {}).get("category", "unspecified"),
                },
            )
            details = inv["metadata"]
            error = inv["error"]
            score = None
            if not error:
                try:
                    score = float(details.get("score"))
                except (TypeError, ValueError):
                    error = "judge response metadata must contain numeric score"
                if score is not None and not 0 <= score <= 1:
                    error = "judge score must be between 0 and 1"
                    score = None
            conn.execute(
                "INSERT OR REPLACE INTO judgements VALUES(?,?,?,?,?,?,?,?)",
                (args.run_id, item["repetition"], item["case_id"], judge_hash, score, error, canon(details), now()),
            )
            judged += 1
            failures += error is not None
        conn.commit()
    emit({"ok": failures == 0, "run_id": args.run_id, "judge_sha256": judge_hash, "judged": judged, "failures": failures})


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="path to trajecta.config.json")
    p.add_argument("--database", type=Path, default=None, help="override SQLite database path from config")
    sub = p.add_subparsers(dest="command", required=True)

    x = sub.add_parser("init", help="initialize config, Dockerfile, mock agent, sandbox container, and database")
    x.add_argument("--skip-docker", action="store_true", help="skip launching the Docker sandbox container")
    x.add_argument("--no-docker-build", action="store_true", help="skip building the Docker image before running")
    x.add_argument("--no-examples", action="store_true", help="skip scaffolding sample dataset and mock agent")
    x.set_defaults(handler=command_init)

    x = sub.add_parser("import-dataset", help="import JSONL rows via JsonlDataset connector")
    x.add_argument("--suite", required=True)
    x.add_argument("--file", type=Path, required=True)
    x.add_argument("--replace", action="store_true")
    x.set_defaults(handler=command_import)

    x = sub.add_parser("run", help="run each dataset case across configured repetitions")
    x.add_argument("--suite", required=True)
    x.add_argument("--adapter", type=Path, required=True)
    x.add_argument("--repetitions", type=int, default=None)
    x.add_argument("--seed", type=int, default=None)
    x.add_argument("--run-id")
    x.add_argument("--judge", default=None, help="optional LLM judge ('builtin' or adapter JSON path)")
    x.add_argument("--strict-stderr", action="store_true", help="fail attempts that write to stderr even if exit code is 0")
    x.add_argument("--fail-fast", action="store_true")
    x.set_defaults(handler=command_run)

    x = sub.add_parser("report", help="print or export a reproducible JSON or static HTML report")
    x.add_argument("--run-id", required=True)
    x.add_argument("--output", type=Path)
    x.add_argument("--format", choices=("auto", "json", "html"), default="auto")
    x.set_defaults(handler=command_report)

    x = sub.add_parser("compare", help="pairwise compare two runs and categorize performance changes")
    x.add_argument("--baseline", required=True)
    x.add_argument("--candidate", required=True)
    x.add_argument("--output", type=Path)
    x.set_defaults(handler=command_compare)

    x = sub.add_parser("diff", help="side-by-side terminal diff of two runs with reproducible failure traces")
    x.add_argument("run_a")
    x.add_argument("run_b")
    x.add_argument("--json", action="store_true", help="emit JSON diff instead of terminal text")
    x.add_argument("--max-trace-chars", type=int, default=400)
    x.set_defaults(handler=command_diff)

    x = sub.add_parser("dashboard", help="generate a local HTML experiment dashboard")
    x.add_argument("--output", type=Path, required=True)
    x.set_defaults(handler=command_dashboard)

    x = sub.add_parser("judge", help="score existing run outputs with a command-based LLM judge")
    x.add_argument("--run-id", required=True)
    x.add_argument("--judge", default=None, help="judge adapter JSON path or 'builtin'")
    x.set_defaults(handler=command_judge)

    x = sub.add_parser("register-benchmark", help="register a suite with explicit access visibility")
    x.add_argument("--name", required=True)
    x.add_argument("--suite", required=True)
    x.add_argument("--visibility", choices=("private", "shared", "public"), default="private")
    x.add_argument("--description", default="")
    x.set_defaults(handler=command_register_benchmark)

    x = sub.add_parser("benchmarks", help="list registered benchmarks")
    x.set_defaults(handler=command_benchmarks)

    x = sub.add_parser("trajectory", help="export raw agent outputs and recorded response metadata")
    x.add_argument("--run-id", required=True)
    x.set_defaults(handler=command_trajectory)

    x = sub.add_parser("describe", help="emit machine-readable JSON manifest of schemas, commands, and CI setup")
    x.set_defaults(handler=command_describe)

    x = sub.add_parser("setup-ci", help="generate CI/CD pipeline configuration files (github, gitlab, shell)")
    x.add_argument("--provider", choices=("github", "gitlab", "shell", "all"), default="github")
    x.add_argument("--output", type=Path, default=None)
    x.add_argument("--suite", default="sample")
    x.add_argument("--dataset", default="examples/sample_dataset.jsonl")
    x.add_argument("--baseline-adapter", default="examples/mock_agent.json")
    x.add_argument("--candidate-adapter", default="examples/mock_agent.json")
    x.add_argument("--repetitions", type=int, default=None)
    x.add_argument("--max-regression", type=float, default=None)
    x.add_argument("--max-p95-latency-increase-pct", type=float, default=None)
    x.add_argument("--no-strict-stderr", action="store_true")
    x.add_argument("--with-docker", action="store_true")
    x.set_defaults(handler=command_setup_ci)

    x = sub.add_parser("ci", help="all-in-one CI runner: import, baseline/candidate runs, HTML report, gate, and auto-diff")
    x.add_argument("--suite", default="sample")
    x.add_argument("--dataset", type=Path, default=None)
    x.add_argument("--candidate-adapter", type=Path, required=True)
    x.add_argument("--baseline-adapter", type=Path, default=None)
    x.add_argument("--baseline-run-id", default=None)
    x.add_argument("--candidate-run-id", default=None)
    x.add_argument("--repetitions", type=int, default=None)
    x.add_argument("--seed", type=int, default=None)
    x.add_argument("--judge", default=None, help="judge adapter JSON path or 'builtin'")
    x.add_argument("--strict-stderr", action="store_true")
    x.add_argument("--fail-fast", action="store_true")
    x.add_argument("--skip-docker", action="store_true")
    x.add_argument("--output-dir", type=Path, default=Path("reports"))
    x.add_argument("--max-regression", type=float, default=None)
    x.add_argument("--max-failure-rate-increase", type=float, default=None)
    x.add_argument("--max-p95-latency-increase-pct", type=float, default=None)
    x.add_argument("--skip-latency-gate", action="store_true")
    x.set_defaults(handler=command_ci)

    return p


def main(argv: list[str] | None = None) -> None:
    parsed = parser().parse_args(argv)
    parsed.handler(parsed)


if __name__ == "__main__":
    main()
