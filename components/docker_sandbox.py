"""Docker sandbox lifecycle management and isolated coding executor."""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
from typing import Any

from config import resolve_path


def _run_docker(args: list[str], timeout: float = 60, stdin_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args],
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def inspect_container(container_name: str) -> tuple[bool, bool]:
    """Return (exists, running) for *container_name*."""
    try:
        proc = _run_docker(["inspect", "-f", "{{.State.Running}}", container_name], timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False, False
    if proc.returncode != 0:
        return False, False
    return True, proc.stdout.strip().lower() == "true"


def launch_sandbox(
    docker_cfg: dict[str, Any],
    base_dir: Path | None = None,
    build: bool = True,
) -> dict[str, Any]:
    """Ensure the Docker sandbox image is built and its container is running."""
    image = str(docker_cfg.get("image", "trajecta-sandbox:latest"))
    container = str(docker_cfg.get("container_name", "trajecta-sandbox"))
    if shutil.which("docker") is None:
        return {
            "available": False,
            "running": False,
            "action": "docker_not_installed",
            "image": image,
            "container": container,
            "error": "docker CLI not found in PATH",
        }

    exists, running = inspect_container(container)
    if running:
        return {
            "available": True,
            "running": True,
            "action": "already_running",
            "image": image,
            "container": container,
            "error": None,
        }

    if exists:
        try:
            started = _run_docker(["start", container], timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "available": True,
                "running": False,
                "action": "start_failed",
                "image": image,
                "container": container,
                "error": str(exc),
            }
        ok = started.returncode == 0
        return {
            "available": True,
            "running": ok,
            "action": "started" if ok else "start_failed",
            "image": image,
            "container": container,
            "error": None if ok else (started.stderr.strip() or "docker start failed"),
        }

    dockerfile = resolve_path(docker_cfg.get("dockerfile", "Dockerfile"), base_dir)
    context_dir = dockerfile.parent if dockerfile.parent.exists() else Path(".")
    if build:
        try:
            built = _run_docker(["build", "-t", image, "-f", str(dockerfile), str(context_dir)], timeout=300)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {
                "available": True,
                "running": False,
                "action": "build_failed",
                "image": image,
                "container": container,
                "error": str(exc),
            }
        if built.returncode != 0:
            return {
                "available": True,
                "running": False,
                "action": "build_failed",
                "image": image,
                "container": container,
                "error": built.stderr.strip() or "docker build failed",
            }

    run_args = [
        "run",
        "-d",
        "--name",
        container,
        "--network",
        str(docker_cfg.get("network", "none")),
        "--memory",
        str(docker_cfg.get("memory_limit", "512m")),
        "--cpus",
        str(docker_cfg.get("cpus", "1.0")),
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        image,
    ]
    try:
        launched = _run_docker(run_args, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {
            "available": True,
            "running": False,
            "action": "launch_failed",
            "image": image,
            "container": container,
            "error": str(exc),
        }
    ok = launched.returncode == 0
    return {
        "available": True,
        "running": ok,
        "action": "launched" if ok else "launch_failed",
        "image": image,
        "container": container,
        "error": None if ok else (launched.stderr.strip() or "docker run failed"),
    }


class DockerCodingExecutor:
    """ExecutionComponent that runs untrusted coding tests inside a Docker container."""

    def __init__(self, docker_cfg: dict[str, Any]) -> None:
        self.container_name = str(docker_cfg.get("container_name", "trajecta-sandbox"))
        self.timeout_seconds = float(docker_cfg.get("timeout_seconds", 15))

    def is_available(self) -> bool:
        if shutil.which("docker") is None:
            return False
        _, running = inspect_container(self.container_name)
        return running

    def execute(self, request: dict[str, Any]) -> dict[str, Any]:
        if not self.is_available():
            return {
                "ok": False,
                "passed": None,
                "score": None,
                "rationale": "requires running coding sandbox container; host execution is disabled",
                "error": f"docker container '{self.container_name}' is not running",
                "required_capability": "coding-sandbox",
                "sandbox": "docker",
            }

        prompt = str(request.get("prompt", ""))
        completion = str(request.get("completion", ""))
        test_code = str(request.get("test", ""))
        entry_point = str(request.get("entry_point", ""))

        program = f"{prompt}\n{completion}\n"
        if test_code:
            program += f"\n{test_code}\n"
        if entry_point:
            program += f"\ncheck({entry_point})\n"

        wrapper = (
            "import json, sys\n"
            "code = sys.stdin.read()\n"
            "ns = {}\n"
            "exec(compile(code, '<sandbox>', 'exec'), ns, ns)\n"
        )
        # Send the target program over stdin to python inside the container
        payload_script = f"{wrapper}"
        # Pass program cleanly via python -c running a JSON-decoded payload
        runner = (
            "import json, sys; "
            "data = json.load(sys.stdin); "
            "ns = {}; "
            "exec(compile(data['program'], '<trajecta-sandbox>', 'exec'), ns, ns)"
        )
        try:
            proc = _run_docker(
                ["exec", "-i", self.container_name, "python", "-c", runner],
                timeout=self.timeout_seconds,
                stdin_text=json.dumps({"program": program}),
            )
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "passed": False,
                "score": 0.0,
                "rationale": f"sandbox execution timed out after {self.timeout_seconds}s",
                "error": "sandbox_timeout",
                "sandbox": "docker",
                "container": self.container_name,
            }
        except OSError as exc:
            return {
                "ok": False,
                "passed": None,
                "score": None,
                "rationale": "docker sandbox invocation failed",
                "error": str(exc),
                "sandbox": "docker",
                "container": self.container_name,
            }

        passed = proc.returncode == 0
        return {
            "ok": True,
            "passed": passed,
            "score": float(passed),
            "rationale": "sandbox tests passed" if passed else "sandbox tests failed",
            "returncode": proc.returncode,
            "stderr": proc.stderr.strip()[:500],
            "sandbox": "docker",
            "container": self.container_name,
        }
