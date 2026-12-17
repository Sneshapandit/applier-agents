"""The three ways to reach a model. Each one takes a prompt + a Pydantic schema
and returns a plain dict (parsed JSON). Validation happens in llm_client.py.

No provider ever gets tools: models only return JSON.
"""
from __future__ import annotations

import json
import time
import os
import re
import subprocess
from pathlib import Path


class ProviderError(Exception):
    """The provider failed this call (bad output, timeout, not installed...)."""


class ProviderLimitReached(ProviderError):
    """Usage limit / quota hit. The router stops using this provider for the run."""


class BaseProvider:
    name = "base"

    def complete(self, system: str, prompt: str, schema: dict) -> dict:
        raise NotImplementedError

    def available(self) -> bool:
        return True


# ---------------------------------------------------------------- Ollama
class OllamaProvider(BaseProvider):
    """Local Qwen or Llama through Ollama's native chat API with a JSON schema."""

    name = "local"

    def __init__(self, model: str, base_url: str, num_ctx: int = 16384, temperature: float = 0.1, timeout: int = 120):
        self.model = model
        self.base_url = base_url or "http://localhost:11434"
        self.options = {"num_ctx": num_ctx, "temperature": temperature}
        self.timeout = timeout

    def complete(self, system: str, prompt: str, schema: dict) -> dict:
        import ollama

        client = ollama.Client(host=self.base_url, timeout=self.timeout)
        try:
            resp = client.chat(
                model=self.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": prompt}],
                format=schema,          # JSON schema constraint; never combined with tools
                options=self.options,
            )
        except ollama.ResponseError as e:
            if "not found" in str(e).lower():
                raise ProviderError(f"Ollama model {self.model} is not pulled. Run: ollama pull {self.model}") from e
            raise ProviderError(f"Ollama error: {e}") from e
        except Exception as e:  # connection refused, timeout
            raise ProviderError(f"Ollama not reachable at {self.base_url}: {e}") from e
        return _parse_json(resp.message.content)


# ----------------------------------------------------------- Claude Code
class ClaudeCodeProvider(BaseProvider):
    """`claude -p` on your Claude Pro plan, as a text-only backend.

    All tools and MCP servers are switched off, it runs in an empty folder, and
    the prompt goes in on stdin. ANTHROPIC_API_KEY is removed from its
    environment unless you allowed API billing, so calls use your Pro plan.
    """

    name = "claude_code"
    _LIMIT_WORDS = ("usage limit", "rate limit", "limit reached", "rate_limit", "quota", "billing_error", "credit balance")

    def __init__(self, binary: str, working_dir: str | Path, extra_args: list[str], timeout: int = 180, allow_api_billing: bool = False):
        self.binary = binary or "claude"
        self.working_dir = Path(working_dir)
        self.extra_args = list(extra_args)
        self.timeout = timeout
        self.allow_api_billing = allow_api_billing

    def build_command(self, system: str, schema: dict) -> list[str]:
        return [
            self.binary, "-p", "Follow the instructions in the input and reply with JSON only.",
            "--output-format", "json",
            "--json-schema", json.dumps(schema),
            "--system-prompt", system,
            "--permission-mode", "dontAsk",
            *self.extra_args,
        ]

    def complete(self, system: str, prompt: str, schema: dict) -> dict:
        self.working_dir.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        if not self.allow_api_billing:
            env.pop("ANTHROPIC_API_KEY", None)
        try:
            proc = subprocess.run(
                self.build_command(system, schema), input=prompt, capture_output=True, text=True,
                encoding="utf-8", cwd=self.working_dir, env=env, timeout=self.timeout,
            )
        except FileNotFoundError as e:
            raise ProviderError(f"Claude Code not found ({self.binary}). Install it and run `claude` once to sign in.") from e
        except subprocess.TimeoutExpired as e:
            raise ProviderError("Claude Code timed out") from e
        return self.parse_output(proc.stdout, proc.stderr, proc.returncode)

    def parse_output(self, stdout: str, stderr: str = "", returncode: int = 0) -> dict:
        try:
            data = json.loads(stdout)
        except json.JSONDecodeError:
            text = (stdout + " " + stderr).lower()
            if any(w in text for w in self._LIMIT_WORDS):
                raise ProviderLimitReached("Claude usage limit reached")
            raise ProviderError(f"Claude Code returned non-JSON output (exit {returncode}): {stderr.strip()[:200]}")

        if data.get("is_error") or returncode != 0:
            msg = str(data.get("result", "")) + " " + str(data.get("subtype", ""))
            if any(w in msg.lower() for w in self._LIMIT_WORDS):
                raise ProviderLimitReached("Claude usage limit reached")
            raise ProviderError(f"Claude Code error: {msg.strip()[:200]}")

        if isinstance(data.get("structured_output"), dict):
            return data["structured_output"]
        return _parse_json(str(data.get("result", "")))


# ----------------------------------------------------------------- Gemini
class GeminiProvider(BaseProvider):
    """Google Gemini with its built-in JSON schema mode."""

    name = "gemini"

    def __init__(self, model: str, api_key: str, timeout: int = 120, fallback_models: list[str] | None = None):
        self.model = model
        self.fallback_models = fallback_models or []
        self.api_key = api_key
        self.timeout = timeout
        self.last_tokens = 0

    def available(self) -> bool:
        return bool(self.api_key)

    def complete(self, system: str, prompt: str, schema: dict) -> dict:
        if not self.api_key:
            raise ProviderError("GEMINI_API_KEY is not set")
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=self.api_key)
        config = types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
            temperature=0.2,
        )
        resp, last_err = None, None
        # Busy (503) is common and short-lived: retry, then try the fallback model.
        for model in [self.model] + [m for m in self.fallback_models if m != self.model]:
            for attempt in range(3):
                try:
                    resp = client.models.generate_content(model=model, contents=prompt, config=config)
                    break
                except Exception as e:
                    text = str(e).lower()
                    if "429" in text or "quota" in text or "resource_exhausted" in text:
                        raise ProviderLimitReached("Gemini quota reached") from e
                    last_err = e
                    if "503" in text or "unavailable" in text or "overloaded" in text or "500" in text:
                        time.sleep(5 * (attempt + 1))
                        continue
                    raise ProviderError(f"Gemini error: {e}") from e
            if resp is not None:
                break
        if resp is None:
            raise ProviderError(f"Gemini error: {last_err}")
        usage = getattr(resp, "usage_metadata", None)
        self.last_tokens = int(getattr(usage, "total_token_count", 0) or 0)
        return _parse_json(resp.text or "")


# ------------------------------------------------------------------ utils
_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def _parse_json(text: str) -> dict:
    """Parse a JSON object, tolerating ```json fences and text around it."""
    cleaned = _FENCE.sub("", text.strip())
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find("{"), cleaned.rfind("}")
        if start == -1 or end <= start:
            raise ProviderError("Model did not return JSON")
        try:
            data = json.loads(cleaned[start:end + 1])
        except json.JSONDecodeError as e:
            raise ProviderError("Model returned broken JSON") from e
    if not isinstance(data, dict):
        raise ProviderError("Model returned JSON that is not an object")
    return data
