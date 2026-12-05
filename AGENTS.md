# AGENTS.md — Automated Setup & CI/CD Guide for Coding Agents

This file gives autonomous coding agents everything needed to understand, wire, and run **Trajecta** in CI/CD with minimal context.

## 1. Machine-Readable Discovery (Start Here)

Run one command to get the full JSON schema of commands, wire contracts, exit codes, and config defaults:

```bash
python trajecta.py describe
```

- **Runtime:** Python `>=3.10`, **zero external Python dependencies** (`stdlib` + SQLite).
- **Primary config:** `trajecta.config.json` (scaffolded by `init`).
- **Sandbox container:** `Dockerfile` (non-root Python 3.10 slim, `--network=none`).

---

## 2. Exit Codes

| Code | Meaning |
| :--- | :--- |
| `0` | Success / CI regression gate passed |
| `1` | CI regression gate failed (`score_delta`, `failure_rate_delta`, or `latency_p95_delta_pct` exceeded budget) |
| `2` | Invalid arguments, malformed JSON/dataset, missing run ID, or non-comparable runs |

---

## 3. Agent & Judge Contracts

1. **Adapter config JSON** (`--adapter my_agent.json`):
   ```json
   {
     "command": ["python", "path/to/agent.py"],
     "timeout_seconds": 60,
     "strict_stderr": true,
     "environment": {}
   }
   ```
2. **Agent `stdin` (1 JSON line per case/repetition):**
   `{"case_id": "...", "input": "...", "metadata": {...}, "run_id": "...", "repetition": 0, "seed": 0}`
3. **Agent `stdout` (JSON object):**
   `{"output": "..."}` (any additional keys are stored in `response_metadata_json`).
4. **Built-in LLM Judge (`--judge builtin` or `examples/llm_judge.json`):**
   - Uses [llm_judge.py](llm_judge.py) (zero-dependency `urllib.request`) supporting `openai` (any OpenAI-compatible endpoint), `gemini`, and `anthropic`.
   - Reads credentials from `TRAJECTA_JUDGE_API_KEY` or provider env vars (`OPENAI_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`), configured via `trajecta.config.json` (`judge.provider`, `judge.model`, `judge.base_url`) or `TRAJECTA_JUDGE_*` env overrides.
   - Custom judge `stdout` JSON contract: `{"output": "rationale", "score": 0.0}` (`score` must be numeric in `[0, 1]`).
5. **Dataset JSONL line:**
   `{"task_id": "...", "category": "mathematics|objective|coding|...", "input": "...", "reference_answer": "...", "metadata": {}}`
   - Set `"require_exact_io": true` in `metadata` for tasks requiring exact input/output sequences (deterministic only, no judge).

---

## 4. Fast CI/CD Integration Recipes

### Option A: Generate Pipeline Files Automatically
```bash
python trajecta.py setup-ci \
  --provider github \
  --suite my_suite \
  --dataset path/to/dataset.jsonl \
  --baseline-adapter path/to/baseline.json \
  --candidate-adapter path/to/candidate.json
```
Supported `--provider` values: `github` (`.github/workflows/trajecta-eval.yml`), `gitlab` (`ci/gitlab-ci.trajecta.yml`), `shell` (`ci/run_trajecta_ci.sh`), `all`.

### Option B: Single-Command CI Runner (`trajecta.py ci`)
Use `trajecta.py ci` in any CI step. It initializes SQLite, imports `--dataset` (`--replace`), runs baseline + candidate, exports `reports/candidate.html`, `reports/compare.json`, and `reports/dashboard.html`, enforces the regression gate, and automatically prints a `PASS -> FAIL` diff with `stdin`/`stdout`/`stderr` traces to `stderr` if gated:

```bash
python trajecta.py ci \
  --suite my_suite \
  --dataset path/to/dataset.jsonl \
  --baseline-adapter path/to/baseline.json \
  --candidate-adapter path/to/candidate.json \
  --strict-stderr \
  --max-regression 0.0 \
  --max-p95-latency-increase-pct 20 \
  --output-dir reports
```
*(Pass `--skip-docker` on runners without a Docker daemon, or `--baseline-run-id <id>` when comparing against a cached SQLite baseline.)*

---

## 5. Verification Command

```bash
python -m unittest discover -s tests -v
```
