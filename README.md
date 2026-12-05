# Trajecta

**Reproducible local dataset evaluation, trajectory tracking, and regression gating for command-line agents.**

Trajecta is built as a zero-dependency (`Python >=3.10` stdlib + SQLite) systems harness around four core invariants: **process/container isolation**, **content-addressed provenance**, **combinatorial reliability estimation**, and **deterministic CI failure reproduction**.

---

## Systems Engineering Architecture

### 1. Process & Sandbox Isolation Boundaries
* **Subprocess JSON IPC (`trajecta_eval.py:invoke`):** Agents and judges execute as isolated child OS processes (`subprocess.run`) receiving canonical single-line JSON on `stdin` and emitting structured JSON on `stdout`, with `os.environ` overlays per adapter.
* **Per-Task Timeouts & Clean-Stderr Assertions:** Every attempt measures wall-clock duration with `time.perf_counter()`, honors per-case `metadata.timeout_seconds` overrides, persists raw `exit_code`, `stdin_json`, `stdout_text`, and `stderr_text`, and fails the attempt under `--strict-stderr` if `stderr` is non-empty even when `exit_code == 0` and `stdout` is valid JSON.
* **Fail-Closed Container Execution (`components/docker_sandbox.py`):** Coding evaluations never fall back to host `exec()`. `HumanEvalHarnessEvaluator` requires an `ExecutionComponent` (`DockerCodingExecutor`) backed by a non-root container (`Dockerfile`) launched with `--network none`, `--cap-drop=ALL`, `--security-opt=no-new-privileges`, memory/CPU cgroup limits (`512m` / `1.0` CPU), and per-exec timeouts. If the container is unavailable, execution fails closed (`score=None, passed=None`).

### 2. Content-Addressed Provenance & Relational Store
* **Canonical Hashing:** `canon()` (`sort_keys=True, separators=(",", ":")`) produces deterministic byte representations hashed via SHA-256 into `dataset_sha256`, `adapter_sha256`, and `judge_sha256`, alongside `source_sha256` and `normalized_sha256` in `benchmarks/manifest.json`.
* **Immutable Snapshots & Git Tagging:** Each `run` pins an immutable row in `dataset_snapshots` and captures `git rev-parse --short HEAD`, `git rev-parse --abbrev-ref HEAD`, and `git status --porcelain` (`git_commit`, `git_branch`, `git_dirty`) in SQLite (`PRAGMA foreign_keys = ON`, `ON DELETE CASCADE`, with additive `PRAGMA table_info` schema migrations).
* **Pairing Invariant:** `compare` and `diff` refuse to pair two runs unless both `suite` and `dataset_sha256` match, aligning attempts on `(repetition, case_id)`.

### 3. Statistical Reliability & Failure-Mode Taxonomy
* **Combinatorial Estimators (`metrics.py`):** Across $n$ repetitions and $c$ passes per task, Trajecta computes exact unbiased $\text{pass@}k = 1 - \frac{\binom{n-c}{k}}{\binom{n}{k}}$ (capability) and $\text{pass}^k = \frac{\binom{c}{k}}{\binom{n}{k}}$ (consistency), flags tasks inside the $0.40 \le c/n \le 0.60$ flakiness band, and computes linear-interpolated `p50` / `p95` latency percentiles.
* **Failure Transition Matrix:** Attempts classify into `passed`, `incorrect_answer`, `timeout`, `dirty_stderr`, `adapter_crash`, `invalid_adapter_response`, `adapter_not_found`, `adapter_error`, or `missing`, producing `before -> after` transition counts and `PASS -> FAIL` / `FAIL -> PASS` diffs with exact reproducible `stdin` payloads.

### 4. Zero-Dependency Execution & CI Surface
* **Stdlib-Only Stack:** CLI orchestration, `urllib.request` multi-provider LLM judging (`llm_judge.py`: OpenAI-compatible, Gemini, Anthropic), self-contained `.html` trace rendering (`html_report.py`), and `ci_gate.py` exit codes (`0` pass, `1` score/failure-rate/p95-latency gate failed, `2` invalid/non-comparable input) require zero third-party packages.

---

## System Design

Trajecta separates **dataset ingestion**, **isolated agent execution**, **hybrid/post-hoc judging**, and **pairwise comparison / CI gating** around a central SQLite store (`.trajecta/evaluations.sqlite3`).

### End-to-End Architecture & Data Flow

```mermaid
flowchart LR
    subgraph Sources["1. Dataset Ingestion & Provenance"]
        InitBench["initialize_benchmarks.py\n(GSM8K, HumanEval, BBH)"]
        CustomJSONL["Custom JSONL Files"]
        Manifest["benchmarks/manifest.json\n(source & normalized SHA-256)"]
        InitBench --> Manifest
        InitBench --> CustomJSONL
    end

    subgraph CLI["2. Trajecta Core CLI (trajecta_eval.py + trajecta.config.json)"]
        InitCmd["init (DB + config + Dockerfile + Docker sandbox)"]
        ImportCmd["import-dataset (via JsonlDataset)"]
        RunCmd["run (routed evaluators + configurable repetitions)"]
        JudgeCmd["judge (post-hoc LLM scoring)"]
        AnalyzeCmd["report / trajectory / compare / dashboard"]
    end

    subgraph Subprocess["3. Isolated Adapters & Sandbox"]
        Agent["Agent Adapter CLI\ncommand + env + timeout"]
        Judge["Judge Adapter CLI\nscores reasoning/output 0..1"]
        Docker["Docker Coding Sandbox\n(Dockerfile, --network=none)"]
    end

    subgraph Store["4. SQLite Experiment Store"]
        DB[(".trajecta/evaluations.sqlite3\nsuites, cases, dataset_snapshots,\nruns, attempts, judgements, benchmarks")]
    end

    subgraph Gate["5. Output & CI"]
        JSONOut["JSON Reports & Comparisons"]
        HTMLOut["HTML Experiment Dashboard"]
        CIGate["ci_gate.py\n(--max-regression check)"]
    end

    CustomJSONL --> ImportCmd
    ImportCmd --> DB
    DB --> RunCmd
    RunCmd -- "JSON request per case/rep" --> Agent
    Agent -- "{output, ...metadata}" --> RunCmd
    RunCmd -- "EvaluationRouter (math/objective/coding/hybrid/exact_io)" --> DB
    RunCmd -- "coding tasks" --> Docker
    RunCmd -- "reasoning/hybrid judge" --> Judge

    DB --> JudgeCmd
    JudgeCmd -- "input/output/expected JSON" --> Judge
    Judge -- "{output, score}" --> JudgeCmd
    JudgeCmd --> DB

    DB --> AnalyzeCmd
    AnalyzeCmd --> JSONOut
    AnalyzeCmd --> HTMLOut
    JSONOut --> CIGate
```

### Data Model (SQLite Schema)

Every run pins both the **adapter configuration hash** (`adapter_sha256`) and an immutable **dataset snapshot** (`dataset_sha256`). Pairwise comparison (`compare`) requires both runs to share the same `suite` and `dataset_sha256`.

```mermaid
erDiagram
    suites ||--o{ cases : "contains"
    suites ||--o{ runs : "evaluated in"
    suites ||--o{ benchmarks : "registered as"
    runs ||--o{ attempts : "records"
    dataset_snapshots }o--o{ runs : "snapshots"
    attempts ||--o{ judgements : "scored by"

    suites {
        TEXT name PK
        TEXT created_at
    }
    cases {
        TEXT suite PK,FK
        TEXT case_id PK
        TEXT input_text
        TEXT expected_text
        TEXT metadata_json
        TEXT created_at
    }
    dataset_snapshots {
        TEXT dataset_sha256 PK
        TEXT cases_json
        TEXT created_at
    }
    runs {
        TEXT run_id PK
        TEXT suite FK
        TEXT adapter_json
        TEXT adapter_sha256
        TEXT dataset_sha256
        TEXT evaluator
        INTEGER repetitions
        INTEGER seed
        TEXT started_at
        TEXT completed_at
        TEXT status
        TEXT error
        TEXT git_commit
        TEXT git_branch
        INTEGER git_dirty
    }
    attempts {
        TEXT run_id PK,FK
        INTEGER repetition PK
        TEXT case_id PK
        TEXT output_text
        INTEGER passed
        REAL score
        REAL duration_ms
        TEXT error
        TEXT response_metadata_json
        INTEGER exit_code
        TEXT stderr_text
        TEXT stdout_text
        TEXT stdin_json
    }
    judgements {
        TEXT run_id PK
        INTEGER repetition PK
        TEXT case_id PK
        TEXT judge_sha256 PK
        REAL score
        TEXT error
        TEXT details_json
        TEXT judged_at
    }
    benchmarks {
        TEXT name PK
        TEXT suite FK
        TEXT visibility
        TEXT description
        TEXT registered_at
    }
```

### Evaluation Routing & Connector Layer (`components/`, `plugins/`, `config.py`)

`trajecta_eval.py` connects `JsonlDataset`, `trajecta.config.json`, `EvaluationRouter`, and the `plugins/` registry:

```mermaid
flowchart TD
    CFG["config.py / trajecta.config.json\n(paths, repetitions, docker, routing, benchmarks)"]
    DS["dataset_interface.py\nDatasetRecord & JsonlDataset"]
    ROUTER["components/router.py\nEvaluationRouter"]

    CFG --> ROUTER
    DS --> ROUTER

    ROUTER -- "require_exact_io" --> EXACT["plugins/exact_text.py\n(deterministic exact I/O)"]
    ROUTER -- "mathematics" --> MATH["components/math.py\nMathNumericEvaluator + Judge if needed"]
    ROUTER -- "objective / reasoning" --> OBJ["components/reasoning.py\nBBHExactEvaluator + reasoning + Judge"]
    ROUTER -- "coding" --> CODE["components/coding.py\nHumanEvalHarness + DockerCodingExecutor"]
    ROUTER -- "all other tasks" --> HYB["components/reasoning.py\nHybridEvaluator (deterministic + Judge)"]
```

* **Math (`mathematics` / `math`):** Checks exact numeric answers via `MathNumericEvaluator` and feeds reasoning to the LLM judge when needed (`math_judge_policy`: `if_needed`, `always`, or `never`).
* **Objective (`objective` / `reasoning`):** Combines deterministic normalized exact match (`BBHExactEvaluator`) with reasoning conclusion extraction and LLM judge verification.
* **Coding (`coding` / `code`):** Runs tests inside the isolated Docker sandbox (`Dockerfile` / `DockerCodingExecutor`), refusing host execution if the container is unavailable.
* **Exact I/O (`require_exact_io: true`):** Enforces strict deterministic `ExactTextEvaluator` with no LLM judge override (including math or code tasks requiring exact input/output sequences).
* **All Other Tasks:** Evaluated in hybrid mode (deterministic baseline + LLM judge weighted by `evaluation.hybrid_weights`).

---

## Repository Structure

| Path | Purpose |
| :--- | :--- |
| [AGENTS.md](AGENTS.md) | Concise machine-friendly specification & setup playbook for AI coding agents. |
| [.github/workflows/trajecta-eval.yml](.github/workflows/trajecta-eval.yml) | Ready-to-run GitHub Actions workflow uploading HTML reports as build artifacts. |
| [trajecta.py](trajecta.py) / [pyproject.toml](pyproject.toml) | Convenience CLI entrypoint (`python trajecta.py ...` or `pip install -e .` for `trajecta`). |
| [llm_judge.py](llm_judge.py) | Built-in zero-dependency LLM judge supporting OpenAI-compatible, Gemini, and Anthropic APIs (`--judge builtin`). |
| [ci_templates.py](ci_templates.py) | Machine-readable capability manifest (`describe`) and CI/CD pipeline generators (`setup-ci`). |
| [trajecta.config.json](trajecta.config.json) | Central configuration for DB path, repetition bounds, Docker sandbox, evaluation routing, stability/flakiness bands, benchmark sources, and CI gate defaults. |
| [config.py](config.py) | Config loader, deep-merge defaults, and `init` scaffolding for `trajecta.config.json`, `Dockerfile`, and `examples/` mock agent. |
| [metrics.py](metrics.py) | Stability (`pass@k`, `pass^k`, flakiness flagging), `p50`/`p95` latency percentiles, and Git metadata capture. |
| [html_report.py](html_report.py) | Zero-dependency self-contained static HTML report and dashboard generator (inline CSS/JS). |
| [Dockerfile](Dockerfile) | Non-root Python 3.10 slim sandbox container launched on `init` for isolated coding evaluation. |
| [trajecta_eval.py](trajecta_eval.py) | Main SQLite-backed CLI (`init`, `import-dataset`, `run`, `report`, `compare`, `diff`, `dashboard`, `judge`, `register-benchmark`, `benchmarks`, `trajectory`). |
| [initialize_benchmarks.py](initialize_benchmarks.py) | Downloads, normalizes, SHA-256 hashes, and registers benchmark sources configured in `trajecta.config.json`. |
| [dataset_interface.py](dataset_interface.py) | `DatasetRecord`, `EvaluationDataset` ABC, and `JsonlDataset` adapter. |
| [ci_gate.py](ci_gate.py) | CI regression gate consuming a `compare` JSON file and enforcing `--max-regression`, `--max-failure-rate-increase`, and `--max-p95-latency-increase-pct`. |
| [plugins/](plugins/) | `Evaluator` protocol (`base.py`), registry (`registry.py`), and evaluators (`math_numeric.py`, `bbh.py`, `humaneval.py`, `exact_text.py`). |
| [components/](components/) | `EvaluationRouter` (`router.py`), `DockerCodingExecutor` (`docker_sandbox.py`), hybrid helpers (`hybrid.py`), and domain evaluators (`coding.py`, `math.py`, `reasoning.py`). |
| [tests/](tests/) | Unit and end-to-end tests covering plugins, connectors, routing, Docker lifecycle, CLI, and CI gating. |

---

## Key Protocols & Data Formats

### 1. Adapter Config JSON
Passed via `--adapter` (or `--judge`) to `trajecta_eval.py`:

```json
{
  "command": ["python", "my_agent.py"],
  "timeout_seconds": 60,
  "environment": {
    "MODEL_NAME": "example-model"
  }
}
```
* `command`: Required non-empty array of strings.
* `timeout_seconds`: Positive number (defaults to `60`).
* `environment`: String-to-string mapping merged onto `os.environ` (defaults to `{}`).

### 2. Agent & Judge Subprocess Wire Contract
* **Agent `stdin` (1 JSON line):**
  ```json
  {"case_id": "gsm8k_0000", "input": "...", "metadata": {"category": "mathematics"}, "run_id": "...", "repetition": 0, "seed": 0}
  ```
* **Agent `stdout` (JSON object):** Must include `"output"` as a string; all other keys are persisted in `response_metadata_json`.
  ```json
  {"output": "42", "tokens": 128}
  ```
* **Judge `stdin` (1 JSON line):**
  ```json
  {"run_id": "...", "case_id": "gsm8k_0000", "output": "42", "expected": "42"}
  ```
* **Judge `stdout` (JSON object):** Must include `"output"` (string) and a numeric `"score"` in `[0, 1]`.
  ```json
  {"output": "Exact match", "score": 1.0}
  ```

### 3. JSONL Dataset Format
Each non-empty line in an imported `.jsonl` file accepts:
* `task_id` (or `case_id`): Required non-empty string, unique within the suite.
* `input`: Required non-empty string.
* `reference_answer` (or `expected`): Required string (empty string allowed, e.g., HumanEval prompts).
* `category`: Optional string (defaults to `"unspecified"`).
* `metadata`: Optional JSON object.

---

## Quickstart

Requires **Python 3.10+** (no third-party packages required).

### 1. Initialize the config, Dockerfile, mock agent, and database (30-second quickstart)
```bash
# Scaffolds trajecta.config.json, Dockerfile, examples/sample_dataset.jsonl,
# examples/mock_agent.py, examples/mock_agent.json, and launches Docker sandbox
python trajecta.py init --skip-docker

# Immediately run the built-in mock agent on the sample suite
python trajecta.py import-dataset --suite sample --file examples/sample_dataset.jsonl
python trajecta.py run --suite sample --adapter examples/mock_agent.json --run-id demo-1

# Or fetch, normalize, hash, and register GSM8K, HumanEval, and BBH
python initialize_benchmarks.py
```

### 2. Import a custom JSONL suite
```bash
python trajecta.py import-dataset --suite my_suite --file path/to/dataset.jsonl
```

### 3. Run an evaluation (`--strict-stderr` & git-aware tagging)
```bash
python trajecta.py run \
  --suite my_suite \
  --adapter path/to/adapter.json \
  --repetitions 10 \
  --seed 42 \
  --strict-stderr \
  --run-id baseline-v1
```
Each run automatically records `git rev-parse --short HEAD`, branch name, dirty-tree status, `pass@k`, `pass^k`, `40%–60%` flakiness flags, `p50`/`p95` latency, `exit_code`, and full `stdin`/`stdout`/`stderr` traces.

### 4. Inspect JSON or static HTML reports, trajectories, and dashboard
```bash
# Write self-contained static HTML report (inline CSS/JS, variance bars, expandable traces)
python trajecta.py report --run-id baseline-v1 --output reports/baseline-v1.html

# Write full JSON report (summary stats, pass@k/pass^k, per-case, per-repetition, attempts)
python trajecta.py report --run-id baseline-v1 --output reports/baseline-v1.json

# Export raw agent outputs and response metadata
python trajecta.py trajectory --run-id baseline-v1

# Generate local HTML dashboard across all runs
python trajecta.py dashboard --output reports/dashboard.html
```

### 5. LLM Judging (Built-In `--judge builtin` or Custom Judge)
Trajecta includes a built-in, zero-dependency HTTP LLM judge ([llm_judge.py](llm_judge.py)) supporting **OpenAI-compatible**, **Google Gemini**, and **Anthropic** endpoints via environment variables (`TRAJECTA_JUDGE_API_KEY`, `OPENAI_API_KEY`, `GEMINI_API_KEY`, or `ANTHROPIC_API_KEY`):

```bash
# Configure provider/model in trajecta.config.json (default: openai / gpt-4o-mini) or env vars:
#   TRAJECTA_JUDGE_PROVIDER=openai|gemini|anthropic
#   TRAJECTA_JUDGE_MODEL=gpt-4o-mini
#   TRAJECTA_JUDGE_API_KEY=...

# Inline hybrid judging during a run:
python trajecta.py run --suite my_suite --adapter path/to/adapter.json --judge builtin

# Or post-hoc judging on an existing run:
python trajecta.py judge --run-id baseline-v1 --judge builtin
```
You can also pass `--judge examples/llm_judge.json` or any custom judge adapter JSON.

### 6. Side-by-side diff & CI regression gate (score, failure rate, p95 latency)
```bash
# Terminal diff showing PASS -> FAIL regressions, FAIL -> PASS fixes, and exact stdin/stderr
python trajecta.py diff baseline-v1 candidate-v2

# Machine-readable comparison + CI gate (default 20% max p95 latency jump in config)
python trajecta.py compare \
  --baseline baseline-v1 \
  --candidate candidate-v2 \
  --output reports/compare.json

python ci_gate.py \
  --comparison reports/compare.json \
  --max-regression 0.02 \
  --max-p95-latency-increase-pct 20
```

### 7. Automated Agent Discovery & One-Command CI/CD Setup
```bash
# Machine-readable JSON manifest of all commands, schemas, and exit codes
python trajecta.py describe

# Scaffold CI/CD pipeline templates (github, gitlab, shell, or all)
python trajecta.py setup-ci --provider github --suite my_suite --dataset path/to/dataset.jsonl

# Single-command CI runner (init + import + baseline/candidate + HTML report + gate + auto-diff on failure)
python trajecta.py ci \
  --suite my_suite \
  --dataset path/to/dataset.jsonl \
  --baseline-adapter path/to/baseline.json \
  --candidate-adapter path/to/candidate.json \
  --strict-stderr \
  --skip-docker \
  --output-dir reports
```

`compare` classifies every paired `(repetition, case_id)` attempt into `passed`, `incorrect_answer`, `timeout`, `adapter_crash`, `invalid_adapter_response`, `adapter_not_found`, `adapter_error`, or `missing`, and outputs a `failure_transitions` count map alongside `score_delta`.

---

## Running Tests

```bash
python -m unittest discover -s tests
```
