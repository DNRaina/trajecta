# Trajecta

**Reproducible local dataset evaluation, trajectory tracking, and regression gating for command-line agents.**

Trajecta is a zero-dependency Python (standard library + SQLite) evaluation harness. It treats both agents and LLM judges as isolated subprocesses communicating via JSON over `stdin`/`stdout`, content-hashes datasets and adapter configs with SHA-256, enforces multi-repetition runs (`10–50` repetitions) to measure variance, and tracks per-attempt failure transitions across experiments.

---

## System Design

Trajecta separates **dataset ingestion**, **agent execution**, **post-hoc judging**, and **pairwise comparison / CI gating** around a central SQLite store (`.trajecta/evaluations.sqlite3`).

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

    subgraph CLI["2. Trajecta Core CLI (trajecta_eval.py)"]
        ImportCmd["import-dataset / register-benchmark"]
        RunCmd["run (10-50 repetitions)"]
        JudgeCmd["judge (post-hoc scoring)"]
        AnalyzeCmd["report / trajectory / compare / dashboard"]
    end

    subgraph Subprocess["3. Isolated Subprocess Adapters (JSON stdin/stdout)"]
        Agent["Agent Adapter CLI\ncommand + env + timeout"]
        Judge["Judge Adapter CLI\nscores recorded output 0..1"]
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
    RunCmd -- "exact_text/v1 + duration_ms" --> DB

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

### Extensibility Layer (`dataset_interface.py`, `plugins/`, `components/`)

Alongside the core CLI, the repository defines modular contracts for dataset normalization, domain-specific evaluators, and execution isolation:

```mermaid
flowchart TD
    DS["dataset_interface.py\nDatasetRecord & EvaluationDataset ABC\n(JsonlDataset)"]
    COMP["components/protocol.py\nExecutionComponent & EvaluatorComponent"]
    REG["plugins/registry.py\nEvaluator Protocol & EvaluationResult"]

    COMP --> C1["components/math.py"]
    COMP --> C2["components/coding.py\n(container/VM boundary)"]
    COMP --> C3["components/reasoning.py"]

    REG --> P1["plugins/math_numeric.py\n(math_numeric v1.0.0)"]
    REG --> P2["plugins/bbh.py\n(bbh_exact v1.0.0)"]
    REG --> P3["plugins/humaneval.py\n(humaneval_harness v1.0.0\nrefuses host execution)"]
```

> **Note:** `trajecta_eval.py` currently evaluates `run` attempts with `exact_text/v1` (`output == expected`) and uses subprocess adapters for `judge`. The `plugins/`, `components/`, and `dataset_interface.py` modules provide the typed contract and domain evaluator implementations for extending beyond exact text matching.

---

## Repository Structure

| Path | Purpose |
| :--- | :--- |
| [trajecta_eval.py](trajecta_eval.py) | Main SQLite-backed CLI (`init`, `import-dataset`, `run`, `report`, `compare`, `dashboard`, `judge`, `register-benchmark`, `benchmarks`, `trajectory`). |
| [initialize_benchmarks.py](initialize_benchmarks.py) | Downloads, normalizes, SHA-256 hashes, and imports GSM8K (100), HumanEval (164), and BBH (100) into `benchmarks/`. |
| [dataset_interface.py](dataset_interface.py) | `DatasetRecord`, `EvaluationDataset` ABC, and `JsonlDataset` adapter. |
| [ci_gate.py](ci_gate.py) | CI regression gate consuming a `compare` JSON file and enforcing `--max-regression`. |
| [plugins/](plugins/) | `Evaluator` protocol (`base.py`), registry (`registry.py`), and evaluators (`math_numeric.py`, `bbh.py`, `humaneval.py`). |
| [components/](components/) | `ExecutionComponent` and `EvaluatorComponent` protocols (`protocol.py`) and domain boundaries (`coding.py`, `math.py`, `reasoning.py`). |
| [tests/test_plugins.py](tests/test_plugins.py) | Unit tests for the built-in evaluator plugins. |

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

### 1. Initialize the database or load public benchmarks
```bash
# Option A: Create an empty SQLite store at .trajecta/evaluations.sqlite3
python trajecta_eval.py init

# Option B: Fetch, normalize, hash, and register GSM8K, HumanEval, and BBH
python initialize_benchmarks.py
```

### 2. Import a custom JSONL suite
```bash
python trajecta_eval.py import-dataset --suite my_suite --file path/to/dataset.jsonl
```

### 3. Run an evaluation (`10` to `50` repetitions)
```bash
python trajecta_eval.py run \
  --suite my_suite \
  --adapter path/to/adapter.json \
  --repetitions 10 \
  --seed 42 \
  --run-id baseline-v1
```

### 4. Inspect reports, trajectories, and dashboard
```bash
# Write full JSON report (summary stats + per-repetition breakdown + attempts)
python trajecta_eval.py report --run-id baseline-v1 --output reports/baseline-v1.json

# Export raw agent outputs and response metadata
python trajecta_eval.py trajectory --run-id baseline-v1

# Generate local HTML dashboard
python trajecta_eval.py dashboard --output reports/dashboard.html
```

### 5. Post-hoc LLM judging
```bash
python trajecta_eval.py judge --run-id baseline-v1 --judge path/to/judge_adapter.json
```

### 6. Compare runs & enforce a CI regression gate
```bash
python trajecta_eval.py compare \
  --baseline baseline-v1 \
  --candidate candidate-v2 \
  --output reports/compare.json

# Fails with exit code 1 if score_delta < -0.02 (or 2 if no comparable delta)
python ci_gate.py --comparison reports/compare.json --max-regression 0.02
```

`compare` classifies every paired `(repetition, case_id)` attempt into `passed`, `incorrect_answer`, `timeout`, `adapter_crash`, `invalid_adapter_response`, `adapter_not_found`, `adapter_error`, or `missing`, and outputs a `failure_transitions` count map alongside `score_delta`.

---

## Running Tests

```bash
python -m unittest discover -s tests
```
