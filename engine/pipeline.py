"""
Orchestrates the full loop for one bug:

  reason (drive browser to reproduce) -> collect evidence -> verify (independent
  + N deterministic replays) -> generate regression test -> persist everything.

This is the deterministic spine; the only non-deterministic part is the model's
exploration inside reproduce().
"""
from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass, asdict
from typing import Optional

from . import db
from .browser_agent import BrowserAgent
from .claude import ClaudeClient
from .config import Config
from .reasoner import reproduce
from .verifier import verify
from .testgen import generate_playwright_test


def run_generated_test(test_path: str, base_url: str) -> tuple[bool, str]:
    """Run a generated regression test against a deployment and report the
    outcome. Used to record both halves of the red/green claim: red against the
    build the bug was found on, green against the build that fixes it."""
    env = dict(os.environ, TARGET_BASE_URL=base_url)
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", test_path],
        env=env, capture_output=True, text=True, timeout=300,
    )
    output = (proc.stdout + proc.stderr)[-8000:]
    return proc.returncode == 0, output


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
    model: str
    usage: dict


def run_pipeline(
    cfg: Config,
    target_url: str,
    bug_title: str,
    bug_description: str,
    headless: bool = True,
    tests_out_dir: str = "generated_tests",
    runs_root: str = "runs",
) -> PipelineResult:
    # One place builds the model client; one cheap call proves the key and the
    # model work before we spend time launching a browser. A bad key fails here
    # in a second instead of halfway through a run.
    claude = ClaudeClient.from_config(cfg)
    claude.preflight()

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
                    claude=claude,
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
                db.record_evidence(conn, run_id, "usage", None,
                                   claude.usage.as_dict(cfg.model))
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
                headless=headless,
            )

            if os.path.exists(trace):
                db.record_evidence(conn, run_id, "trace", trace, None)
            if verification.signature:
                db.record_evidence(conn, run_id, "signature", None,
                                   verification.signature)
            db.record_evidence(conn, run_id, "bodies", agent.bodies.root,
                               agent.bodies.manifest)

            test_path = None
            test_id = None
            if verification.verified:
                path, source = generate_playwright_test(
                    bug_title=bug_title,
                    bug_description=bug_description,
                    base_url=target_url,
                    driving_actions=verification.driving_actions,
                    failing_entry=verification.failing_entry,
                    out_dir=tests_out_dir,
                )
                test_id = db.save_test(conn, run_id, "playwright-pytest", path, source)
                test_path = path

                # Record that the test is RED against the build the bug was
                # found on. Without this the central claim - fails before the
                # fix, passes after - is never written down anywhere.
                passed, output = run_generated_test(path, target_url)
                db.record_execution(conn, test_id, passed, output)
                if passed:
                    verification.reason = (
                        "generated test unexpectedly PASSED against the build the "
                        "bug was reproduced on; the test does not discriminate"
                    )

            status = "reproduced" if verification.verified else "not_reproduced"
            # The verifier's reason is the useful half when a run does not
            # verify: "not deterministic across replays" and "reproduced a
            # working flow" are very different outcomes for the model's claim.
            summary = reason.summary
            if verification.reason:
                summary = f"{summary}\nverifier: {verification.reason}"
            db.finish_run(
                conn, run_id, status, verification.verified,
                verification.attempts, summary,
            )

            return PipelineResult(
                run_id=run_id,
                reproduced=reason.reproduced,
                verified=verification.verified,
                confirmations=verification.confirmations,
                attempts=verification.attempts,
                summary=summary,
                failing_entry=verification.failing_entry,
                test_path=test_path,
                run_dir=run_dir,
                model=cfg.model,
                usage=claude.usage.as_dict(cfg.model),
            )
        except Exception as e:  # noqa: BLE001 - record and re-raise for visibility
            db.finish_run(conn, run_id, "error", None, 0, None, str(e))
            raise
