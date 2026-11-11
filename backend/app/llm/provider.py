"""LLM providers.

Two real providers plus deterministic fallback:
- zai: local z-ai CLI (OpenAI-compatible chat output), used in this sandbox.
- openai: any OpenAI-compatible HTTP endpoint (LLM_BASE_URL + LLM_API_KEY + LLM_MODEL).
- none: deterministic mode - agents execute scripted tool plans; every event is
  still real tool execution, and the mode is clearly labeled (never presented
  as LLM reasoning).
"""
from __future__ import annotations

import json
import re
import subprocess
import tempfile
import uuid
from pathlib import Path

import httpx

from app.config import get_settings


class LLMResponse:
    def __init__(self, content: str, model: str, mode: str, raw_usage: dict | None = None):
        self.content = content
        self.model = model
        self.mode = mode  # llm | deterministic
        self.usage = raw_usage or {}


class LLMNotAvailable(Exception):
    pass


def _strip_fences(text: str) -> str:
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    return (m.group(1) if m else text).strip()


def parse_json_action(text: str) -> dict:
    """Parse the model's JSON action. Raises LLMNotAvailable-compatible ValueError on garbage."""
    cleaned = _strip_fences(text)
    # try direct parse
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass
    # try to find first {...} block
    m = re.search(r"\{.*\}", cleaned, re.S)
    if m:
        try:
            return json.loads(m.group(0))
        except json.JSONDecodeError:
            pass
    raise ValueError(f"model response is not valid JSON action: {text[:200]}")


class ZaiCliProvider:
    """Uses the `z-ai chat` CLI (available in this sandbox)."""

    name = "zai"
    model = "glm-4-plus"

    def chat(self, system_prompt: str, user_prompt: str, temperature: float | None = None) -> LLMResponse:
        s = get_settings()
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tf:
            out_path = Path(tf.name)
        try:
            cmd = ["z-ai", "chat", "-p", user_prompt[:24000], "-s", system_prompt[:8000], "-o", str(out_path)]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=s.llm_timeout_seconds, shell=False)
            except FileNotFoundError:
                raise LLMNotAvailable("z-ai CLI not found")
            if proc.returncode != 0:
                raise LLMNotAvailable(f"z-ai chat failed: {proc.stderr.strip()[:300] or proc.stdout.strip()[:300]}")
            if not out_path.exists():
                raise LLMNotAvailable("z-ai chat produced no output file")
            data = json.loads(out_path.read_text(encoding="utf-8"))
            content = data["choices"][0]["message"]["content"]
            return LLMResponse(content=content, model=data.get("model", self.model), mode="llm",
                               raw_usage=data.get("usage"))
        finally:
            out_path.unlink(missing_ok=True)


class OpenAICompatProvider:
    """Any OpenAI-compatible chat completions endpoint."""

    name = "openai"

    def __init__(self):
        s = get_settings()
        if not s.llm_base_url or not s.llm_api_key:
            raise LLMNotAvailable("LLM_BASE_URL/LLM_API_KEY not configured")
        self.base_url = s.llm_base_url.rstrip("/")
        self.api_key = s.llm_api_key
        self.model = s.llm_model or "gpt-4o-mini"

    def chat(self, system_prompt: str, user_prompt: str, temperature: float | None = None) -> LLMResponse:
        s = get_settings()
        resp = httpx.post(
            f"{self.base_url}/chat/completions",
            headers={"Authorization": f"Bearer {self.api_key}"},
            json={
                "model": self.model,
                "temperature": s.llm_temperature if temperature is None else temperature,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            },
            timeout=s.llm_timeout_seconds,
        )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return LLMResponse(content=content, model=data.get("model", self.model), mode="llm",
                           raw_usage=data.get("usage"))


def get_llm():
    """Factory honoring LLM_PROVIDER; falls back to deterministic mode (no exception)."""
    s = get_settings()
    provider = (s.llm_provider or "").lower()
    if provider == "zai":
        try:
            return ZaiCliProvider()
        except Exception:
            pass
    if provider == "openai" or (provider == "" and s.llm_base_url and s.llm_api_key):
        try:
            return OpenAICompatProvider()
        except Exception:
            pass
    if provider == "" and not s.llm_base_url:
        # auto-detect the sandbox z-ai CLI
        try:
            p = ZaiCliProvider()
            return p
        except Exception:
            return None
    return None


def llm_mode_label() -> str:
    llm = get_llm()
    if llm is None:
        return "deterministic"
    return f"llm:{getattr(llm, 'name', 'unknown')}"
