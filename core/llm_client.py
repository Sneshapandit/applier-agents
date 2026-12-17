"""One entry point for every model call: LLMClient.complete(task, ...).

For each task, config.yaml gives an ordered list of providers. The client tries
them in order and returns the first answer that
  1. passes the Pydantic schema, and
  2. is accepted by the optional `accept` check (used for "ambiguous" scores).
Every prompt passes the identity leak guard first. Budgets persist on disk.
"""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable, TypeVar

from pydantic import BaseModel, ValidationError

from core.identity import assert_no_discovery_leak
from core.llm_providers import (
    BaseProvider, ClaudeCodeProvider, GeminiProvider, OllamaProvider,
    ProviderError, ProviderLimitReached,
)

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(Exception):
    """No provider produced a valid answer for this task."""


@dataclass
class LLMResult:
    data: BaseModel
    provider: str
    attempts: list[str] = field(default_factory=list)   # e.g. ["local: ambiguous", "claude_code: ok"]


# ------------------------------------------------------------------ budget
class Budget:
    """Daily counters saved in tracker/budget_state.json (survive crashes)."""

    def __init__(self, path: str | Path, cfg: dict, today: date | None = None):
        self.path = Path(path)
        self.daily_claude = int(cfg.get("daily_claude_calls", 25))
        self.per_app = int(cfg.get("max_cloud_calls_per_application", 4))
        self.daily_gemini_tokens = int(cfg.get("daily_gemini_tokens", 200000))
        self.today = (today or date.today()).isoformat()
        self.state = self._load()
        self.exhausted: set[str] = set()      # providers that hit a limit this run

    def _load(self) -> dict:
        if self.path.exists():
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
                if state.get("date") == self.today:
                    return state
            except (json.JSONDecodeError, OSError):
                pass
        return {"date": self.today, "claude_calls": 0, "gemini_tokens": 0, "per_app": {}}

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)

    def allows(self, provider: str, app_id: str | None) -> bool:
        if provider in self.exhausted:
            return False
        if provider == "local":
            return True
        if app_id and self.state["per_app"].get(app_id, 0) >= self.per_app:
            return False
        if provider == "claude_code":
            return self.state["claude_calls"] < self.daily_claude
        if provider == "gemini":
            return self.state["gemini_tokens"] < self.daily_gemini_tokens
        return True

    def record(self, provider: str, app_id: str | None, tokens: int = 0) -> None:
        if provider == "local":
            return
        if provider == "claude_code":
            self.state["claude_calls"] += 1
        if provider == "gemini":
            self.state["gemini_tokens"] += tokens
        if app_id:
            self.state["per_app"][app_id] = self.state["per_app"].get(app_id, 0) + 1
        self.save()

    def summary(self) -> str:
        return (f"Claude calls {self.state['claude_calls']}/{self.daily_claude}, "
                f"Gemini tokens {self.state['gemini_tokens']}/{self.daily_gemini_tokens}")


# ------------------------------------------------------------------ client
class LLMClient:
    def __init__(self, routing: dict[str, list[str]], providers: dict[str, BaseProvider], budget: Budget):
        self.routing = routing
        self.providers = providers
        self.budget = budget

    @classmethod
    def from_config(cls, cfg: dict, local_model: str, project_root: Path) -> "LLMClient":
        llm = cfg["llm"]
        p = llm["providers"]
        providers: dict[str, BaseProvider] = {
            "local": OllamaProvider(
                model=local_model, base_url=p["local"].get("base_url", ""),
                num_ctx=p["local"].get("num_ctx", 16384), temperature=p["local"].get("temperature", 0.1),
                timeout=p["local"].get("timeout_seconds", 120),
            ),
            "claude_code": ClaudeCodeProvider(
                binary=p["claude_code"].get("binary", "claude"),
                working_dir=project_root / p["claude_code"].get("working_dir", "sessions/claude_workdir"),
                extra_args=p["claude_code"].get("extra_args", []),
                timeout=p["claude_code"].get("timeout_seconds", 180),
                allow_api_billing=p["claude_code"].get("allow_api_billing", False),
            ),
            "gemini": GeminiProvider(
                model=p["gemini"].get("model", "gemini-3.5-flash-lite"),
                api_key=os.getenv(p["gemini"].get("api_key_env", "GEMINI_API_KEY"), ""),
                timeout=p["gemini"].get("timeout_seconds", 120),
                fallback_models=p["gemini"].get("fallback_models", []),
            ),
        }
        budget = Budget(project_root / cfg["paths"]["budget_state"], llm.get("budget", {}))
        return cls(llm["routing"], providers, budget)

    def complete(
        self,
        task: str,
        system: str,
        prompt: str,
        schema: type[T],
        app_id: str | None = None,
        accept: Callable[[T], bool] | None = None,
    ) -> LLMResult:
        assert_no_discovery_leak(system, where=f"{task} system prompt")
        assert_no_discovery_leak(prompt, where=f"{task} prompt")
        json_schema = schema.model_json_schema()

        order = self.routing.get(task)
        if not order:
            raise LLMUnavailable(f"No routing set for task {task!r} in config.yaml")

        attempts: list[str] = []
        fallback: LLMResult | None = None      # valid but not "accepted" (e.g. ambiguous score)
        for name in order:
            provider = self.providers.get(name)
            if provider is None or not provider.available():
                attempts.append(f"{name}: not configured")
                continue
            if not self.budget.allows(name, app_id):
                attempts.append(f"{name}: budget used up")
                continue
            try:
                raw = provider.complete(system, prompt, json_schema)
            except ProviderLimitReached as e:
                self.budget.exhausted.add(name)
                attempts.append(f"{name}: {e}")
                log.warning("%s: %s; skipping it for the rest of this run", name, e)
                continue
            except ProviderError as e:
                attempts.append(f"{name}: {e}")
                log.info("%s failed for %s: %s", name, task, e)
                continue
            self.budget.record(name, app_id, tokens=getattr(provider, "last_tokens", 0))

            try:
                data = schema.model_validate(raw)
            except ValidationError as e:
                attempts.append(f"{name}: invalid JSON ({e.error_count()} errors)")
                continue

            if accept is not None and not accept(data):
                attempts.append(f"{name}: valid but ambiguous, asking next provider")
                fallback = fallback or LLMResult(data, name, list(attempts))
                continue

            attempts.append(f"{name}: ok")
            return LLMResult(data, name, attempts)

        if fallback is not None:
            fallback.attempts = attempts + [f"used {fallback.provider} (no better answer)"]
            return fallback
        raise LLMUnavailable(f"All providers failed for {task}: " + "; ".join(attempts))
