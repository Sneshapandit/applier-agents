"""The Coordinator: runs the agent team in order, passes the blackboard along, and keeps going if one agent fails
(the failure goes in the summary). Same safety rules as the single-program daily run."""
from __future__ import annotations

from agents.base import Blackboard
from agents.team import PIPELINE
from core.report import Report


def run_team(cfg: dict, candidate, tracker, input_file: str | None = None, no_send: bool = False,
             no_email: bool = False, pipeline=None) -> Blackboard:
    mode = cfg["run"].get("mode", "approve")
    may_send = mode in ("approve", "live") and not no_send
    bb = Blackboard(cfg=cfg, candidate=candidate, tracker=tracker, report=Report(), input_file=input_file,
                    may_send=may_send, auto=mode == "live" and may_send, no_email=no_email)
    if not may_send:
        bb.report.add("Run", "Sending was off for this run" + (" (--no-send)" if no_send else f" (run.mode is {mode})"))
    for n, cls in enumerate(pipeline or PIPELINE, 1):
        agent = cls()
        print(f"== {n}. {agent.name} agent: {agent.role}")
        try:
            result, secs = agent(bb)
            print(f"   {agent.name}: {result} ({secs:.0f}s)")
            bb.report.add("Run", f"{agent.name} agent: {result}", echo=False)
        except SystemExit:
            raise
        except Exception as e:                    # one agent failing never stops the others
            bb.report.add("Alerts", f"{agent.name} agent failed: {e}")
    return bb
