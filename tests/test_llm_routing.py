import json
from datetime import date

import pytest

from core import identity as idm
from core.hardware import GpuInfo, choose_local_model
from core.identity import DiscoveryIdentity, IdentityLeakError, register_discovery_secrets
from core.llm_client import Budget, LLMClient, LLMUnavailable
from core.llm_providers import BaseProvider, ClaudeCodeProvider, ProviderError, ProviderLimitReached, _parse_json
from core.models import FitJudgement, ParsedJob

LLM_CFG = {
    "local_model": "auto",
    "local_models": {"qwen": "qwen3:4b-instruct-2507-q4_K_M", "llama_large": "llama3.1:8b", "llama_small": "llama3.2:3b"},
    "qwen_gpu_match": "RTX 5050",
    "llama_large_min_free_vram_gb": 10,
}


# ------------------------------------------------------------- hardware
@pytest.mark.parametrize("gpu, expected", [
    (GpuInfo("NVIDIA GeForce RTX 5050 Laptop GPU", 7.5), "qwen3:4b-instruct-2507-q4_K_M"),
    (GpuInfo("NVIDIA GeForce RTX 4090", 22.0), "llama3.1:8b"),
    (GpuInfo("NVIDIA GeForce RTX 3050", 3.8), "llama3.2:3b"),
    (GpuInfo(), "llama3.2:3b"),
])
def test_auto_model_choice(gpu, expected):
    assert choose_local_model(LLM_CFG, gpu)[0] == expected


def test_forced_model_choice():
    assert choose_local_model({**LLM_CFG, "local_model": "llama"}, GpuInfo("RTX 5050", 7))[0] == "llama3.2:3b"
    assert choose_local_model({**LLM_CFG, "local_model": "qwen"}, GpuInfo())[0].startswith("qwen3")


# ----------------------------------------------------------- fakes
class Fake(BaseProvider):
    def __init__(self, name, replies):
        self.name, self.replies, self.calls, self.last_tokens = name, list(replies), 0, 10

    def complete(self, system, prompt, schema):
        self.calls += 1
        r = self.replies.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def judge(p, s):
    return {"projects_experience_score": p, "seniority_score": s, "reasoning": "x"}


def client(tmp_path, providers, routing, budget_cfg=None):
    b = Budget(tmp_path / "budget.json", budget_cfg or {"daily_claude_calls": 5}, today=date(2026, 12, 14))
    return LLMClient(routing, {p.name: p for p in providers}, b)


# ----------------------------------------------------------- routing
def test_local_answer_used_when_valid(tmp_path):
    local, cloud = Fake("local", [judge(90, 90)]), Fake("claude_code", [])
    r = client(tmp_path, [local, cloud], {"score_fit": ["local", "claude_code"]}).complete("score_fit", "s", "p", FitJudgement)
    assert r.provider == "local" and cloud.calls == 0


def test_invalid_json_escalates(tmp_path):
    local = Fake("local", [{"projects_experience_score": "lots"}])
    cloud = Fake("claude_code", [judge(80, 80)])
    r = client(tmp_path, [local, cloud], {"score_fit": ["local", "claude_code"]}).complete("score_fit", "s", "p", FitJudgement)
    assert r.provider == "claude_code"


def test_ambiguous_escalates_and_falls_back(tmp_path):
    local = Fake("local", [judge(75, 75)])
    cloud = Fake("claude_code", [ProviderLimitReached("limit")])
    c = client(tmp_path, [local, cloud], {"score_fit": ["local", "claude_code"]})
    r = c.complete("score_fit", "s", "p", FitJudgement, accept=lambda j: j.projects_experience_score > 85)
    assert r.provider == "local"                     # nothing better, keep the local answer
    assert "claude_code" in c.budget.exhausted


def test_all_fail_raises(tmp_path):
    c = client(tmp_path, [Fake("local", [ProviderError("down")])], {"parse_post": ["local"]})
    with pytest.raises(LLMUnavailable):
        c.complete("parse_post", "s", "p", ParsedJob)


def test_budget_caps_and_persists(tmp_path):
    cloud = Fake("claude_code", [judge(90, 90)] * 3)
    c = client(tmp_path, [cloud], {"t": ["claude_code"]}, {"daily_claude_calls": 2})
    c.complete("t", "s", "p", FitJudgement)
    c.complete("t", "s", "p", FitJudgement)
    with pytest.raises(LLMUnavailable):
        c.complete("t", "s", "p", FitJudgement)
    saved = json.loads((tmp_path / "budget.json").read_text())
    assert saved["claude_calls"] == 2
    again = Budget(tmp_path / "budget.json", {"daily_claude_calls": 2}, today=date(2026, 12, 14))
    assert not again.allows("claude_code", None)
    tomorrow = Budget(tmp_path / "budget.json", {"daily_claude_calls": 2}, today=date(2026, 12, 15))
    assert tomorrow.allows("claude_code", None)


def test_prompt_leak_blocked(tmp_path):
    register_discovery_secrets(DiscoveryIdentity("Apple", "d@x.net", "", "", "", "p"))
    try:
        c = client(tmp_path, [Fake("local", [judge(1, 1)])], {"t": ["local"]})
        with pytest.raises(IdentityLeakError):
            c.complete("t", "s", "found via d@x.net", FitJudgement)
    finally:
        idm._FORBIDDEN = []


# ------------------------------------------------------- Claude output
def test_claude_command_has_no_tools(tmp_path):
    p = ClaudeCodeProvider("claude", tmp_path, ["--tools", "", "--disallowedTools", "*", "--strict-mcp-config"])
    cmd = p.build_command("sys", {"type": "object"})
    assert cmd[cmd.index("--tools") + 1] == "" and "--strict-mcp-config" in cmd and "--json-schema" in cmd


def test_claude_parses_structured_output(tmp_path):
    p = ClaudeCodeProvider("claude", tmp_path, [])
    out = json.dumps({"type": "result", "is_error": False, "result": "", "structured_output": {"a": 1}})
    assert p.parse_output(out) == {"a": 1}
    assert p.parse_output(json.dumps({"is_error": False, "result": "```json\n{\"b\": 2}\n```"})) == {"b": 2}


def test_claude_limit_detected(tmp_path):
    p = ClaudeCodeProvider("claude", tmp_path, [])
    with pytest.raises(ProviderLimitReached):
        p.parse_output(json.dumps({"is_error": True, "result": "Claude usage limit reached. Resets at 5pm"}), "", 1)


def test_parse_json_tolerates_chatter():
    assert _parse_json('Sure! {"x": 1} hope that helps') == {"x": 1}
