import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from components.docker_sandbox import DockerCodingExecutor, launch_sandbox
from components.router import EvaluationRouter
from config import DEFAULT_CONFIG, ensure_project_files, load_config
from dataset_interface import JsonlDataset
from plugins.registry import get as get_plugin


class ConnectorAndRoutingTests(unittest.TestCase):
    def test_registry_normalizes_versioned_identifiers(self):
        self.assertEqual(get_plugin("math_numeric/v1").identifier, "math_numeric")
        self.assertEqual(get_plugin("bbh_exact/v1").identifier, "bbh_exact")
        self.assertEqual(get_plugin("humaneval_harness/v1").identifier, "humaneval_harness")
        self.assertEqual(get_plugin("exact_text/v1").identifier, "exact_text")

    def test_ensure_project_files_creates_config_and_dockerfile(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_path = root / "trajecta.config.json"
            res = ensure_project_files(config_path=cfg_path)
            self.assertTrue(res["config_created"])
            self.assertTrue(res["dockerfile_created"])
            self.assertTrue(cfg_path.exists())
            self.assertTrue((root / "Dockerfile").exists())
            loaded = load_config(cfg_path)
            self.assertEqual(loaded["database"], DEFAULT_CONFIG["database"])

    def test_jsonl_dataset_allows_empty_reference_for_coding(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds_path = Path(tmp) / "coding.jsonl"
            ds_path.write_text(
                json.dumps(
                    {
                        "task_id": "HumanEval/0",
                        "category": "coding",
                        "input": "def foo(): pass",
                        "reference_answer": "",
                        "metadata": {"evaluator": "humaneval_harness"},
                    }
                )
                + "\n",
                encoding="utf-8",
            )
            records = list(JsonlDataset(ds_path).load())
            self.assertEqual(len(records), 1)
            self.assertEqual(records[0].reference_answer, "")

    def test_math_exact_and_if_needed_judge(self):
        judge_calls = []

        def fake_judge(task, output, det, reason):
            judge_calls.append((task["task_id"], reason))
            return {"score": 0.6, "error": None, "details": {"score": 0.6}}

        router = EvaluationRouter(DEFAULT_CONFIG, judge_fn=fake_judge)
        math_task = {
            "task_id": "m1",
            "category": "mathematics",
            "input": "What is 6 * 7?",
            "reference_answer": "#### 42",
            "metadata": {},
        }
        # Exact answer passes -> judge not needed under if_needed policy
        pass_res = router.evaluate(math_task, "Step 1: 6*7 = 42. Answer: 42")
        self.assertTrue(pass_res["passed"])
        self.assertEqual(pass_res["score"], 1.0)
        self.assertEqual(len(judge_calls), 0)

        # Wrong numeric answer -> judge is invoked on reasoning
        fail_res = router.evaluate(math_task, "Step 1: 6*7 = 41")
        self.assertFalse(fail_res["passed"])
        self.assertEqual(len(judge_calls), 1)
        self.assertAlmostEqual(fail_res["score"], 0.3)

    def test_objective_exact_plus_reasoning_logic(self):
        def fake_judge(task, output, det, reason):
            return {"score": 0.8, "error": None, "details": {"score": 0.8}}

        router = EvaluationRouter(DEFAULT_CONFIG, judge_fn=fake_judge)
        obj_task = {
            "task_id": "o1",
            "category": "objective",
            "input": "Is 2 prime?",
            "reference_answer": "Yes",
            "metadata": {},
        }
        res = router.evaluate(obj_task, "2 has only factors 1 and 2. Therefore, the answer is Yes")
        self.assertTrue(res["metadata"]["reasoning_analysis"]["extracted_matches_expected"])
        self.assertAlmostEqual(res["score"], (0.75 + 0.8) / 2)
        self.assertTrue(res["passed"])

    def test_other_tasks_hybrid_and_exact_io_exception(self):
        judge_calls = []

        def fake_judge(task, output, det, reason):
            judge_calls.append(task["task_id"])
            return {"score": 0.9, "error": None, "details": {"score": 0.9}}

        router = EvaluationRouter(DEFAULT_CONFIG, judge_fn=fake_judge)

        other_task = {
            "task_id": "g1",
            "category": "summarization",
            "input": "Summarize",
            "reference_answer": "Short summary",
            "metadata": {},
        }
        hyb = router.evaluate(other_task, "Different phrasing")
        self.assertEqual(hyb["metadata"]["mode"], "hybrid")
        self.assertEqual(judge_calls, ["g1"])
        self.assertAlmostEqual(hyb["score"], 0.45)

        exact_io_task = {
            "task_id": "io1",
            "category": "mathematics",
            "input": "Emit exact seq",
            "reference_answer": "1,2,3",
            "metadata": {"require_exact_io": True},
        }
        exact_res = router.evaluate(exact_io_task, "1,2,3")
        self.assertEqual(exact_res["metadata"]["mode"], "exact_io")
        self.assertTrue(exact_res["passed"])
        self.assertEqual(judge_calls, ["g1"])  # judge was NOT called for exact_io

    def test_coding_uses_docker_sandbox_and_never_runs_on_host(self):
        mock_executor = MagicMock()
        mock_executor.execute.return_value = {
            "ok": True,
            "passed": True,
            "score": 1.0,
            "rationale": "sandbox tests passed",
            "sandbox": "docker",
        }
        router = EvaluationRouter(DEFAULT_CONFIG, coding_executor=mock_executor)
        code_task = {
            "task_id": "HumanEval/0",
            "category": "coding",
            "input": "def add(a, b):\n",
            "reference_answer": "",
            "metadata": {"entry_point": "add", "test": "def check(c): assert c(1, 2) == 3"},
        }
        res = router.evaluate(code_task, "    return a + b")
        self.assertTrue(res["passed"])
        mock_executor.execute.assert_called_once()

    @patch("components.docker_sandbox.shutil.which", return_value="/usr/bin/docker")
    @patch("components.docker_sandbox._run_docker")
    def test_launch_sandbox_builds_and_runs_container(self, mock_run, _mock_which):
        # 1) inspect -> not found, 2) build -> ok, 3) run -> ok
        mock_run.side_effect = [
            MagicMock(returncode=1, stdout="", stderr="No such object"),
            MagicMock(returncode=0, stdout="built", stderr=""),
            MagicMock(returncode=0, stdout="container123", stderr=""),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            status = launch_sandbox(DEFAULT_CONFIG["docker"], base_dir=Path(tmp))
        self.assertTrue(status["available"])
        self.assertTrue(status["running"])
        self.assertEqual(status["action"], "launched")
        self.assertEqual(mock_run.call_count, 3)

    @patch("components.docker_sandbox.shutil.which", return_value=None)
    def test_docker_executor_refuses_when_docker_missing(self, _mock_which):
        executor = DockerCodingExecutor(DEFAULT_CONFIG["docker"])
        res = executor.execute({"prompt": "", "completion": "print(1)"})
        self.assertIsNone(res["score"])
        self.assertIsNone(res["passed"])


if __name__ == "__main__":
    unittest.main()
