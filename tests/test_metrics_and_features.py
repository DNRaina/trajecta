import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from metrics import capture_git_metadata, compute_stability, pass_at_k, pass_pow_k, percentile

ROOT = Path(__file__).resolve().parent.parent


class MetricsAndNewFeaturesTests(unittest.TestCase):
    def _run_py(self, script: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(ROOT / script), *args],
            capture_output=True,
            text=True,
            check=check,
        )

    def test_pass_at_k_pass_pow_k_and_flakiness(self):
        self.assertAlmostEqual(pass_at_k(10, 5, 1), 0.5)
        self.assertAlmostEqual(pass_pow_k(10, 5, 1), 0.5)
        self.assertEqual(pass_at_k(4, 4, 2), 1.0)
        self.assertEqual(pass_pow_k(4, 3, 4), 0.0)
        self.assertIsNone(pass_at_k(3, 2, 5))

        attempts = [
            {"case_id": "flaky_case", "repetition": i, "passed": int(i % 2 == 0), "score": float(i % 2 == 0), "duration_ms": 10.0 + i, "error": None}
            for i in range(10)
        ] + [
            {"case_id": "solid_case", "repetition": i, "passed": 1, "score": 1.0, "duration_ms": 5.0, "error": None}
            for i in range(10)
        ]
        stab = compute_stability(attempts, k_values=[1, 3, 5], flakiness_band=(0.4, 0.6))
        self.assertEqual(stab["flaky_cases"], ["flaky_case"])
        self.assertIn("1", stab["pass_at_k"])
        self.assertIn("5", stab["pass_pow_k"])

    def test_percentiles_and_git_capture(self):
        self.assertEqual(percentile([10.0, 20.0, 30.0, 40.0, 50.0], 50.0), 30.0)
        self.assertAlmostEqual(percentile([10.0, 20.0, 30.0, 40.0, 50.0], 95.0), 48.0)
        git_info = capture_git_metadata(ROOT)
        self.assertIn("commit", git_info)
        self.assertIn("branch", git_info)
        self.assertIn("dirty", git_info)

    def test_init_mock_agent_diff_html_report_strict_stderr_and_latency_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg_path = work / "trajecta.config.json"

            # 1. Init scaffolds sample_dataset.jsonl + 15-line mock_agent.py + adapter
            init_out = json.loads(self._run_py("trajecta.py", "--config", str(cfg_path), "init", "--skip-docker").stdout)
            self.assertTrue(init_out["ok"])
            sample_ds = Path(init_out["sample_dataset"])
            mock_adapter = Path(init_out["mock_adapter"])
            self.assertTrue(sample_ds.exists())
            self.assertTrue(Path(init_out["mock_agent"]).exists())
            self.assertTrue(mock_adapter.exists())

            # Lower min_repetitions for fast test execution
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["run"]["min_repetitions"] = 4
            cfg["run"]["max_repetitions"] = 10
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            # 2. Import sample dataset & run mock agent
            self._run_py("trajecta.py", "--config", str(cfg_path), "import-dataset", "--suite", "sample", "--file", str(sample_ds))
            run_res = json.loads(
                self._run_py(
                    "trajecta.py",
                    "--config",
                    str(cfg_path),
                    "run",
                    "--suite",
                    "sample",
                    "--adapter",
                    str(mock_adapter),
                    "--repetitions",
                    "4",
                    "--run-id",
                    "mock-run",
                ).stdout
            )
            summary = run_res["report"]
            self.assertIn("pass_at_k", summary)
            self.assertIn("pass_pow_k", summary)
            self.assertIn("p50", summary["duration_ms"])
            self.assertIn("p95", summary["duration_ms"])
            self.assertIn("sample_obj_01", summary["flaky_cases"])

            # 3. Export self-contained static HTML report
            html_path = work / "report.html"
            rep_out = json.loads(
                self._run_py("trajecta.py", "--config", str(cfg_path), "report", "--run-id", "mock-run", "--output", str(html_path)).stdout
            )
            self.assertEqual(rep_out["format"], "html")
            html_text = html_path.read_text(encoding="utf-8")
            self.assertIn("FLAKY (40%-60%)", html_text)
            self.assertIn("var-bar", html_text)
            self.assertIn("sample_math_01", html_text)
            self.assertIn("Inspect traces", html_text)

            # 4. Strict stderr check & side-by-side diff
            bad_agent = work / "bad_agent.py"
            bad_agent.write_text(
                "import json, sys\n"
                "req = json.loads(sys.stdin.read())\n"
                "sys.stderr.write('Traceback: unhandled warning\\n')\n"
                "print(json.dumps({'output': '15 * 4 = 60. #### 60'}))\n",
                encoding="utf-8",
            )
            bad_adapter = work / "bad_adapter.json"
            bad_adapter.write_text(json.dumps({"command": [sys.executable, str(bad_agent)]}), encoding="utf-8")

            # Run good baseline & dirty-stderr candidate on a 1-case suite
            tiny_ds = work / "tiny.jsonl"
            tiny_ds.write_text(
                json.dumps({"task_id": "t1", "category": "mathematics", "input": "15*4?", "reference_answer": "#### 60"}) + "\n",
                encoding="utf-8",
            )
            self._run_py("trajecta.py", "--config", str(cfg_path), "import-dataset", "--suite", "tiny", "--file", str(tiny_ds))

            good_agent = work / "good_agent.py"
            good_agent.write_text("import json, sys\nsys.stdin.read()\nprint(json.dumps({'output': '60'}))\n", encoding="utf-8")
            good_adapter = work / "good_adapter.json"
            good_adapter.write_text(json.dumps({"command": [sys.executable, str(good_agent)]}), encoding="utf-8")

            self._run_py("trajecta.py", "--config", str(cfg_path), "run", "--suite", "tiny", "--adapter", str(good_adapter), "--repetitions", "4", "--run-id", "good-run")
            bad_run = json.loads(
                self._run_py(
                    "trajecta.py",
                    "--config",
                    str(cfg_path),
                    "run",
                    "--suite",
                    "tiny",
                    "--adapter",
                    str(bad_adapter),
                    "--repetitions",
                    "4",
                    "--strict-stderr",
                    "--run-id",
                    "bad-run",
                ).stdout
            )
            self.assertEqual(bad_run["report"]["adapter_failures"], 4)

            diff_proc = self._run_py("trajecta.py", "--config", str(cfg_path), "diff", "good-run", "bad-run")
            self.assertIn("PASS -> FAIL", diff_proc.stdout)
            self.assertIn("stdin :", diff_proc.stdout)
            self.assertIn("Traceback: unhandled warning", diff_proc.stdout)

            # 5. CI gate on p95 latency jump (> 20%)
            comp_file = work / "lat_comp.json"
            comp_file.write_text(
                json.dumps({"score_delta": 0.0, "failure_rate_delta": 0.0, "latency_p95_delta_pct": 35.0}),
                encoding="utf-8",
            )
            gate_fail = self._run_py(
                "ci_gate.py",
                "--config",
                str(cfg_path),
                "--comparison",
                str(comp_file),
                "--max-p95-latency-increase-pct",
                "20",
                check=False,
            )
            self.assertEqual(gate_fail.returncode, 1)
            self.assertIn("p95 latency jump", gate_fail.stderr)

    def test_describe_setup_ci_and_all_in_one_ci_runner(self):
        manifest = json.loads(self._run_py("trajecta.py", "describe").stdout)
        self.assertEqual(manifest["tool"], "trajecta")
        self.assertIn("ci", manifest["commands"])
        self.assertIn("setup-ci", manifest["commands"])
        self.assertEqual(manifest["exit_codes"]["1"], "CI regression gate failed (score, failure rate, or p95 latency exceeded budget)")

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg_path = work / "trajecta.config.json"
            self._run_py("trajecta.py", "--config", str(cfg_path), "init", "--skip-docker")
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["run"]["min_repetitions"] = 2
            cfg["run"]["max_repetitions"] = 10
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            # setup-ci generates workflow YAML cleanly
            wf_out = work / "wf.yml"
            setup_res = json.loads(
                self._run_py(
                    "trajecta.py",
                    "--config",
                    str(cfg_path),
                    "setup-ci",
                    "--provider",
                    "github",
                    "--output",
                    str(wf_out),
                    "--suite",
                    "sample",
                    "--repetitions",
                    "4",
                ).stdout
            )
            self.assertTrue(setup_res["ok"])
            self.assertIn("python trajecta.py", wf_out.read_text(encoding="utf-8"))

            # All-in-one ci command: passing run produces HTML, JSON, comparison, dashboard
            ds = work / "ds.jsonl"
            ds.write_text(
                json.dumps({"task_id": "t1", "category": "mathematics", "input": "2+2", "reference_answer": "#### 4"}) + "\n",
                encoding="utf-8",
            )
            good_py = work / "good.py"
            good_py.write_text("import json, sys\nsys.stdin.read()\nprint(json.dumps({'output': '4'}))\n", encoding="utf-8")
            bad_py = work / "bad.py"
            bad_py.write_text("import json, sys\nsys.stdin.read()\nprint(json.dumps({'output': '999'}))\n", encoding="utf-8")
            good_ad = work / "good.json"
            good_ad.write_text(json.dumps({"command": [sys.executable, str(good_py)]}), encoding="utf-8")
            bad_ad = work / "bad.json"
            bad_ad.write_text(json.dumps({"command": [sys.executable, str(bad_py)]}), encoding="utf-8")

            rep_dir = work / "reports"
            ci_pass = self._run_py(
                "trajecta.py",
                "--config",
                str(cfg_path),
                "ci",
                "--suite",
                "ci_suite",
                "--dataset",
                str(ds),
                "--baseline-adapter",
                str(good_ad),
                "--candidate-adapter",
                str(good_ad),
                "--repetitions",
                "2",
                "--skip-docker",
                "--skip-latency-gate",
                "--output-dir",
                str(rep_dir),
            )
            ci_pass_json = json.loads(ci_pass.stdout)
            self.assertTrue(ci_pass_json["ok"])
            self.assertTrue((rep_dir / "candidate.html").exists())
            self.assertTrue((rep_dir / "compare.json").exists())
            self.assertTrue((rep_dir / "dashboard.html").exists())

            # Failing CI run exits 1 and automatically prints PASS -> FAIL diff to stderr
            ci_fail = self._run_py(
                "trajecta.py",
                "--config",
                str(cfg_path),
                "ci",
                "--suite",
                "ci_suite",
                "--baseline-adapter",
                str(good_ad),
                "--candidate-adapter",
                str(bad_ad),
                "--repetitions",
                "2",
                "--skip-docker",
                "--skip-latency-gate",
                "--output-dir",
                str(rep_dir),
                check=False,
            )
            self.assertEqual(ci_fail.returncode, 1)
            self.assertIn("PASS -> FAIL", ci_fail.stderr)
            self.assertIn("CI gate failed", ci_fail.stderr)


if __name__ == "__main__":
    unittest.main()
