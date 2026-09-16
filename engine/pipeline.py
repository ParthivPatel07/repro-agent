"""
Orchestrates the full loop for one bug:

  reason (drive browser to reproduce) -> collect evidence -> verify (independent
  + N deterministic replays) -> generate regression test -> persist everything.

This is the deterministic spine; the only non-deterministic part is the model's
exploration inside reproduce().
"""
from __future__ import annotations

import os
from dataclasses import dataclass, asdict
from typing import Optional

import anthropic

from . import db
from .browser_agent import BrowserAgent
from .config import Config
from .reasoner import reproduce
from .verifier import verify
from .testgen import generate_playwright_test


@dataclass
class PipelineResult:
    run_id: int
    reproduced: bool
    verified: bool
    confirmations: int
    attempts: int
    summary: str
    failing_entry: Optional[dict]
    test_path: Optional[str]
    run_dir: str


def run_pipeline(
    cfg: Config,
    target_url: str,
    bug_title: str,
    bug_description: str,
    headless: bool = True,
    tests_out_dir: str = "generated_tests",
    runs_root: str = "runs",
) -> PipelineResult:
    if not cfg.anthropic_api_key:
        raise RuntimeError(
            "ANTHROPIC_API_KEY is not set. Put it in .env (see .env.example) "
            "before running a reproduction."
        )

    client = anthropic.Anthropic(api_key=cfg.anthropic_api_key)

    with db.connect(cfg.database_url) as conn:
        bug_id = db.create_bug(conn, target_url, bug_title, bug_description)
        run_id = db.start_run(conn, bug_id, cfg.model)
        run_dir = os.path.join(runs_root, str(run_id))
        os.makedirs(run_dir, exist_ok=True)

        seq = {"n": 0}

        try:
            with BrowserAgent(run_dir=run_dir, base_url=target_url, headless=headless) as agent:
                def on_action(tool: str, args: dict, result: dict) -> None:
                    seq["n"] += 1
                    db.record_action(conn, run_id, seq["n"], tool, args, result)
                    if tool == "take_screenshot" and result.get("path"):
                        db.record_evidence(conn, run_id, "screenshot", result["path"], None)

                reason = reproduce(
                    client=client,
                    model=cfg.model,
                    agent=agent,
                    bug_title=bug_title,
                    bug_description=bug_description,
                    max_steps=cfg.max_agent_steps,
                    on_action=on_action,
                )

                # persist the raw evidence streams
                db.record_evidence(conn, run_id, "network", None,
                                   {"entries": agent.network_log[-50:]})
                db.record_evidence(conn, run_id, "console", None,
                                   {"entries": agent.console_log[-50:]})
                trace = os.path.join(run_dir, "trace.zip")

            # Verify AFTER the browser is closed. The agent object still holds
            # its recorded actions and network log, and the deterministic
            # replays inside verify() each start their own Playwright — which
            # cannot run nested inside the original agent's live session.
            verification = verify(
                agent=agent,
                run_dir=run_dir,
                base_url=target_url,
                confirmations_wanted=cfg.reproduce_confirmations,
            )

            if os.path.exists(trace):
                db.record_evidence(conn, run_id, "trace", trace, None)

            test_path = None
            if verification.verified:
                path, source = generate_playwright_test(
                    bug_title=bug_title,
                    bug_description=bug_description,
                    base_url=target_url,
                    driving_actions=verification.driving_actions,
                    failing_entry=verification.failing_entry,
                    out_dir=tests_out_dir,
                )
                db.save_test(conn, run_id, "playwright-pytest", path, source)
                test_path = path

            status = "reproduced" if verification.verified else "not_reproduced"
            db.finish_run(
                conn, run_id, status, verification.verified,
                verification.attempts, reason.summary,
            )

            return PipelineResult(
                run_id=run_id,
                reproduced=reason.reproduced,
                verified=verification.verified,
                confirmations=verification.confirmations,
                attempts=verification.attempts,
                summary=reason.summary,
                failing_entry=verification.failing_entry,
                test_path=test_path,
                run_dir=run_dir,
            )
        except Exception as e:  # noqa: BLE001 - record and re-raise for visibility
            db.finish_run(conn, run_id, "error", None, 0, None, str(e))
            raise
