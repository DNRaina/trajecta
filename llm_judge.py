#!/usr/bin/env python3
"""Zero-dependency built-in LLM judge adapter for Trajecta.

Reads a single Trajecta judge request JSON line from stdin, calls an OpenAI-compatible,
Google Gemini, or Anthropic endpoint via stdlib urllib, and emits {"output": ..., "score": ...}.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys
from typing import Any
import urllib.error
import urllib.request

from config import DEFAULT_CONFIG_PATH, load_config

_PROVIDER_DEFAULTS = {
    "openai": {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "api_key_env": "OPENAI_API_KEY",
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "model": "gemini-2.5-flash",
        "api_key_env": "GEMINI_API_KEY",
    },
    "anthropic": {
        "base_url": "https://api.anthropic.com/v1",
        "model": "claude-3-5-haiku-latest",
        "api_key_env": "ANTHROPIC_API_KEY",
    },
}

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def resolve_api_key(provider: str, judge_cfg: dict[str, Any]) -> str:
    """Resolve judge API key from TRAJECTA_JUDGE_API_KEY, configured env, or provider env."""
    candidates = [
        "TRAJECTA_JUDGE_API_KEY",
        str(judge_cfg.get("api_key_env") or ""),
        _PROVIDER_DEFAULTS[provider]["api_key_env"],
    ]
    for env_name in candidates:
        if env_name and os.environ.get(env_name):
            return os.environ[env_name]
    if judge_cfg.get("api_key_optional") or os.environ.get("TRAJECTA_JUDGE_ALLOW_EMPTY_KEY") == "1":
        return ""
    expected = ", ".join(dict.fromkeys(c for c in candidates if c))
    raise RuntimeError(f"missing LLM judge API key; set one of: {expected}")


def build_prompt(req: dict[str, Any]) -> tuple[str, str]:
    """Return (system_prompt, user_prompt) tailored to the evaluation reason & category."""
    system = (
        "You are a strict evaluation judge. Score the candidate output against the task input and "
        "reference answer. Respond ONLY with a valid JSON object: "
        '{"score": <float between 0.0 and 1.0>, "rationale": "<concise explanation>"}.'
    )
    user = (
        f"Category: {req.get('category', 'unspecified')}\n"
        f"Evaluation reason: {req.get('reason', 'post_hoc_judgement')}\n"
        f"Deterministic check: {json.dumps(req.get('deterministic'), ensure_ascii=False)}\n\n"
        f"Task input:\n{req.get('input', '')}\n\n"
        f"Reference answer:\n{req.get('expected', '')}\n\n"
        f"Candidate output:\n{req.get('output', '')}\n"
    )
    return system, user


def parse_judge_json(raw_text: str) -> tuple[float, str]:
    """Extract numeric score in [0, 1] and rationale from model text output."""
    text = raw_text.strip()
    match = _JSON_BLOCK_RE.search(text)
    if match:
        text = match.group(1)
    elif not text.startswith("{"):
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]

    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("LLM judge response did not parse to a JSON object")
    score = float(payload["score"])
    if not 0.0 <= score <= 1.0:
        raise ValueError(f"LLM judge score out of [0, 1] range: {score}")
    rationale = str(payload.get("rationale") or payload.get("output") or "")
    return score, rationale


def _post_json(url: str, body: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:400]
        raise RuntimeError(f"LLM judge HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM judge request failed: {exc.reason}") from exc


def call_llm_judge(req: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Call the configured LLM provider and return {'output': rationale, 'score': float}."""
    judge_cfg = config.get("judge", {})
    provider = str(os.environ.get("TRAJECTA_JUDGE_PROVIDER") or judge_cfg.get("provider") or "openai").lower()
    if provider not in _PROVIDER_DEFAULTS:
        raise ValueError(f"unsupported judge provider '{provider}'; expected one of {sorted(_PROVIDER_DEFAULTS)}")

    defaults = _PROVIDER_DEFAULTS[provider]
    model = str(os.environ.get("TRAJECTA_JUDGE_MODEL") or judge_cfg.get("model") or defaults["model"])
    base_url = str(os.environ.get("TRAJECTA_JUDGE_BASE_URL") or judge_cfg.get("base_url") or defaults["base_url"]).rstrip("/")
    temperature = float(judge_cfg.get("temperature", 0.0))
    timeout = float(judge_cfg.get("timeout_seconds", 30))
    api_key = resolve_api_key(provider, judge_cfg)

    system_prompt, user_prompt = build_prompt(req)

    if provider == "openai":
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        body = {
            "model": model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        data = _post_json(f"{base_url}/chat/completions", body, headers, timeout)
        content = data["choices"][0]["message"]["content"]
    elif provider == "gemini":
        body = {
            "systemInstruction": {"parts": [{"text": system_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
        }
        url = f"{base_url}/models/{model}:generateContent?key={api_key}"
        data = _post_json(url, body, {}, timeout)
        content = data["candidates"][0]["content"]["parts"][0]["text"]
    else:  # anthropic
        headers = {
            "x-api-key": api_key,
            "anthropic-version": str(judge_cfg.get("anthropic_version", "2023-06-01")),
        }
        body = {
            "model": model,
            "max_tokens": int(judge_cfg.get("max_tokens", 512)),
            "temperature": temperature,
            "system": system_prompt,
            "messages": [{"role": "user", "content": user_prompt}],
        }
        data = _post_json(f"{base_url}/messages", body, headers, timeout)
        content = "".join(part.get("text", "") for part in data.get("content", []) if part.get("type") == "text")

    score, rationale = parse_judge_json(content)
    return {
        "output": rationale,
        "score": score,
        "provider": provider,
        "model": model,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    args = parser.parse_args(argv)

    raw_in = sys.stdin.read().strip()
    if not raw_in:
        print("expected JSON request on stdin", file=sys.stderr)
        raise SystemExit(2)

    try:
        req = json.loads(raw_in)
        config = load_config(args.config)
        result = call_llm_judge(req, config)
    except Exception as exc:
        print(f"llm_judge error: {exc}", file=sys.stderr)
        raise SystemExit(1)

    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
