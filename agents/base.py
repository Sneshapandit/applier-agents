"""Shared pieces for the multi-agent version: the blackboard every agent reads and writes, and the Agent base class.

Each agent has one job and hands its output to the next agent through the blackboard. The coordinator
(agents/coordinator.py) runs them in order. The safety rules are the same as the single-program daily run:
only the Mailer and Inbox agents can send, and only what the Reviewer passed or Snesha marked Y.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.report import Report


@dataclass
class Draft:
    """One application the Writer prepared, passed to the Reviewer."""
    post: Any            # RawPost
    job: Any             # ParsedJob
    fit: Any             # FitResult
    out: Any             # TailorOutput (resume)
    d: Any               # DraftOutput (email + cover letter)
    held: list[str] = field(default_factory=list)
    app_id: str = ""


@dataclass
class Blackboard:
    cfg: dict
    candidate: Any
    tracker: Any
    report: Report
    input_file: str | None = None
    may_send: bool = False           # sending allowed this run (run.mode approve/live and not --no-send)
    auto: bool = False               # run.mode live: Reviewer-passed drafts and due follow-ups are sent without a Y
    no_email: bool = False
    # handed from agent to agent
    posts: list = field(default_factory=list)          # Scout -> Reader
    portal_posts: list = field(default_factory=list)   # Scout -> Company-Site
    parsed: list = field(default_factory=list)         # Reader -> Scorer
    ranked: list = field(default_factory=list)         # Scorer -> Writer: [(ParsedPost, FitResult)] best first
    scored_file: str = ""
    drafts: list[Draft] = field(default_factory=list)  # Writer -> Reviewer
    handoffs: list[str] = field(default_factory=list)  # who passed what to whom, for the summary
    _cache: dict = field(default_factory=dict)

    # shared tools, created once and reused by every agent
    def llm(self):
        if "llm" not in self._cache:
            from main import _make_llm
            self._cache["llm"] = _make_llm(self.cfg)[0]
        return self._cache["llm"]

    def resume_inputs(self):
        if "resume" not in self._cache:
            from main import _resume_inputs
            self._cache["resume"] = _resume_inputs(self.cfg)
        return self._cache["resume"]

    def template(self) -> Path:
        from core.config import PROJECT_ROOT
        resume = self.resume_inputs()[0]
        t = PROJECT_ROOT / resume["meta"].get("paired_latex_template", "data/master_resume_template.tex")
        return t if t.exists() else PROJECT_ROOT / "data" / "master_resume_template.tex"

    def handoff(self, sender: str, receiver: str, what: str) -> None:
        line = f"{sender} -> {receiver}: {what}"
        self.handoffs.append(line)
        print(f"   [{line}]")


class Agent:
    """One job, one run() method. Subclasses set name and role."""
    name = "Agent"
    role = ""

    def run(self, bb: Blackboard) -> str:          # returns a one-line result
        raise NotImplementedError

    def __call__(self, bb: Blackboard) -> tuple[str, float]:
        start = time.time()
        result = self.run(bb)
        return result, time.time() - start
