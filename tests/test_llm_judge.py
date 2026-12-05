from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest

from llm_judge import call_llm_judge, parse_judge_json

ROOT = Path(__file__).resolve().parent.parent


class _MockLLMHandler(BaseHTTPRequestHandler):
    requests_seen: list[tuple[str, dict, str]] = []

    def log_message(self, format, *args):
        return

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length).decode("utf-8"))
        auth = self.headers.get("Authorization") or self.headers.get("x-api-key") or ""
        self.requests_seen.append((self.path, body, auth))

        if self.path.endswith("/chat/completions"):
            resp = {"choices": [{"message": {"content": '```json\n{"score": 0.75, "rationale": "solid reasoning"}\n```'}}]}
        elif ":generateContent" in self.path:
            resp = {"candidates": [{"content": {"parts": [{"text": '{"score": 0.9, "rationale": "gemini ok"}'}]}}]}
        elif self.path.endswith("/messages"):
            resp = {"content": [{"type": "text", "text": '{"score": 0.85, "rationale": "anthropic ok"}'}]}
        else:
            self.send_response(404)
            self.end_headers()
            return

        payload = json.dumps(resp).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class LlmJudgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(("127.0.0.1", 0), _MockLLMHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        _MockLLMHandler.requests_seen.clear()

    def test_parse_judge_json_handles_fences_and_bounds(self):
        score, rationale = parse_judge_json('Here is my verdict:\n```json\n{"score": 0.5, "rationale": "half right"}\n```')
        self.assertEqual(score, 0.5)
        self.assertEqual(rationale, "half right")
        with self.assertRaises(ValueError):
            parse_judge_json('{"score": 1.5, "rationale": "invalid"}')

    def test_call_llm_judge_openai_gemini_and_anthropic(self):
        base = f"http://127.0.0.1:{self.port}"
        req = {"case_id": "c1", "input": "q", "output": "a", "expected": "a", "category": "objective"}

        old_key = os.environ.get("TRAJECTA_JUDGE_API_KEY")
        os.environ["TRAJECTA_JUDGE_API_KEY"] = "test-secret-key"
        try:
            res_oai = call_llm_judge(req, {"judge": {"provider": "openai", "base_url": base, "model": "gpt-4o-mini"}})
            self.assertEqual(res_oai["score"], 0.75)
            self.assertEqual(_MockLLMHandler.requests_seen[-1][2], "Bearer test-secret-key")

            res_gem = call_llm_judge(req, {"judge": {"provider": "gemini", "base_url": base, "model": "gemini-2.5-flash"}})
            self.assertEqual(res_gem["score"], 0.9)
            self.assertIn("key=test-secret-key", _MockLLMHandler.requests_seen[-1][0])

            res_ant = call_llm_judge(req, {"judge": {"provider": "anthropic", "base_url": base, "model": "claude-3-5-haiku-latest"}})
            self.assertEqual(res_ant["score"], 0.85)
            self.assertEqual(_MockLLMHandler.requests_seen[-1][2], "test-secret-key")
        finally:
            if old_key is None:
                os.environ.pop("TRAJECTA_JUDGE_API_KEY", None)
            else:
                os.environ["TRAJECTA_JUDGE_API_KEY"] = old_key

    def test_cli_run_and_judge_with_builtin_llm_judge(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cfg_path = work / "trajecta.config.json"
            subprocess.run(
                [sys.executable, str(ROOT / "trajecta.py"), "--config", str(cfg_path), "init", "--skip-docker"],
                check=True,
                capture_output=True,
                text=True,
            )
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            cfg["run"]["min_repetitions"] = 2
            cfg["run"]["max_repetitions"] = 5
            cfg["judge"]["provider"] = "openai"
            cfg["judge"]["base_url"] = f"http://127.0.0.1:{self.port}"
            cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")

            ds = work / "ds.jsonl"
            ds.write_text(
                json.dumps({"task_id": "o1", "category": "objective", "input": "Sky?", "reference_answer": "Blue"}) + "\n",
                encoding="utf-8",
            )
            subprocess.run(
                [sys.executable, str(ROOT / "trajecta.py"), "--config", str(cfg_path), "import-dataset", "--suite", "s", "--file", str(ds)],
                check=True,
                capture_output=True,
                text=True,
            )

            agent_py = work / "agent.py"
            agent_py.write_text("import json, sys\nsys.stdin.read()\nprint(json.dumps({'output': 'Blue'}))\n", encoding="utf-8")
            agent_cfg = work / "agent.json"
            agent_cfg.write_text(json.dumps({"command": [sys.executable, str(agent_py)]}), encoding="utf-8")

            env = os.environ.copy()
            env["TRAJECTA_JUDGE_API_KEY"] = "test-key"
            run_proc = subprocess.run(
                [
                    sys.executable,
                    str(ROOT / "trajecta.py"),
                    "--config",
                    str(cfg_path),
                    "run",
                    "--suite",
                    "s",
                    "--adapter",
                    str(agent_cfg),
                    "--repetitions",
                    "2",
                    "--judge",
                    "builtin",
                    "--run-id",
                    "builtin-judge-run",
                ],
                env=env,
                check=True,
                capture_output=True,
                text=True,
            )
            summary = json.loads(run_proc.stdout)["report"]
            self.assertEqual(summary["judgements"], 2)
            self.assertAlmostEqual(summary["judge_score"]["mean"], 0.75)


if __name__ == "__main__":
    unittest.main()
