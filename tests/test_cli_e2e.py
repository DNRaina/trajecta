import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent


class CliEndToEndTests(unittest.TestCase):
    def _run_py(self, script: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / script), *args],
            capture_output=True,
            text=True,
            check=check,
        )

    def test_init_import_run_compare_and_ci_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg_path = work / "trajecta.config.json"

            # 1. Init scaffolds config + Dockerfile + SQLite DB (skip docker launch if unavailable)
            init_proc = self._run_py("trajecta_eval.py", "--config", str(cfg_path), "init", "--skip-docker")
            init_out = json.loads(init_proc.stdout)
            self.assertTrue(init_out["ok"])
            self.assertTrue(init_out["config_created"])
            self.assertTrue(init_out["dockerfile_created"])
            self.assertTrue((work / "Dockerfile").exists())

            # Customize repetitions bounds and disable latency noise gate for fast dummy test
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["run"]["min_repetitions"] = 2
            cfg["run"]["max_repetitions"] = 5
            cfg["ci_gate"]["max_p95_latency_increase_pct"] = None
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            # 2. Write mixed dataset (math, objective, general, exact_io)
            ds_path = work / "mixed.jsonl"
            records = [
                {"task_id": "m1", "category": "mathematics", "input": "2+2", "reference_answer": "#### 4"},
                {"task_id": "o1", "category": "objective", "input": "Sky color?", "reference_answer": "Blue"},
                {"task_id": "g1", "category": "open", "input": "Say hi", "reference_answer": "Hello"},
                {
                    "task_id": "io1",
                    "category": "mathematics",
                    "input": "Seq",
                    "reference_answer": "1,2",
                    "metadata": {"require_exact_io": True},
                },
            ]
            ds_path.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")

            imp_proc = self._run_py(
                "trajecta_eval.py", "--config", str(cfg_path), "import-dataset", "--suite", "mixed", "--file", str(ds_path)
            )
            self.assertEqual(json.loads(imp_proc.stdout)["cases"], 4)

            # 3. Create agent & judge scripts + adapter JSONs
            agent_py = work / "agent.py"
            agent_py.write_text(
                "import json, sys\n"
                "req = json.loads(sys.stdin.read())\n"
                "cid = req['case_id']\n"
                "ans = {'m1': '2+2 = 4', 'o1': 'Reasoning... Therefore, the answer is Blue', 'g1': 'Hi there', 'io1': '1,2'}[cid]\n"
                "print(json.dumps({'output': ans}))\n",
                encoding="utf-8",
            )
            judge_py = work / "judge.py"
            judge_py.write_text(
                "import json, sys\n"
                "req = json.loads(sys.stdin.read())\n"
                "print(json.dumps({'output': 'good reasoning', 'score': 0.8}))\n",
                encoding="utf-8",
            )
            agent_cfg = work / "agent.json"
            agent_cfg.write_text(json.dumps({"command": [sys.executable, str(agent_py)]}), encoding="utf-8")
            judge_cfg = work / "judge.json"
            judge_cfg.write_text(json.dumps({"command": [sys.executable, str(judge_py)]}), encoding="utf-8")

            # 4. Run baseline & candidate
            run_base = self._run_py(
                "trajecta_eval.py",
                "--config",
                str(cfg_path),
                "run",
                "--suite",
                "mixed",
                "--adapter",
                str(agent_cfg),
                "--judge",
                str(judge_cfg),
                "--repetitions",
                "2",
                "--run-id",
                "base",
            )
            base_summary = json.loads(run_base.stdout)["report"]
            self.assertEqual(base_summary["attempts"], 8)
            self.assertEqual(base_summary["adapter_failures"], 0)
            self.assertGreater(base_summary["judgements"], 0)

            run_cand = self._run_py(
                "trajecta_eval.py",
                "--config",
                str(cfg_path),
                "run",
                "--suite",
                "mixed",
                "--adapter",
                str(agent_cfg),
                "--judge",
                str(judge_cfg),
                "--repetitions",
                "2",
                "--run-id",
                "cand",
            )
            self.assertTrue(json.loads(run_cand.stdout)["ok"])

            # 5. Compare & CI Gate & Dashboard
            comp_path = work / "compare.json"
            self._run_py(
                "trajecta_eval.py",
                "--config",
                str(cfg_path),
                "compare",
                "--baseline",
                "base",
                "--candidate",
                "cand",
                "--output",
                str(comp_path),
            )
            gate_proc = self._run_py("ci_gate.py", "--config", str(cfg_path), "--comparison", str(comp_path))
            self.assertIn("CI gate passed", gate_proc.stdout)

            dash_path = work / "dashboard.html"
            self._run_py("trajecta_eval.py", "--config", str(cfg_path), "dashboard", "--output", str(dash_path))
            self.assertIn("mixed", dash_path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
