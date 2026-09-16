"""
Verification layer: decides whether the bug was *actually* reproduced, rather
than trusting the model's word. Two checks:

1. Evidence check: did a response with status >= 500 actually appear in the
   captured network log?
2. Determinism check: replay only the driving actions (navigation, clicks,
   typing) in a fresh browser N times and confirm the failure recurs every
   time. A bug that only fails once is not a reliable regression target.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .browser_agent import BrowserAgent, RecordedAction

# Actions that actually drive the app forward (vs. observe it). Only these are
# replayed and only these become the regression test.
DRIVING_TOOLS = {"open_url", "click", "type", "select", "upload_file", "wait"}


@dataclass
class VerifyResult:
    verified: bool
    confirmations: int          # how many replays reproduced the failure
    attempts: int               # how many replays were run
    failing_entry: Optional[dict]
    driving_actions: list[dict]  # the minimal step sequence that triggers it


def _server_error(agent: BrowserAgent) -> Optional[dict]:
    errors = [e for e in agent.network_log if e["status"] >= 500]
    return errors[-1] if errors else None


def _replay_once(driving: list[dict], run_dir: str, base_url: str) -> Optional[dict]:
    """Replay the driving actions in a fresh browser; return the failing (5xx)
    network entry if one occurs, else None."""
    with BrowserAgent(run_dir=run_dir, base_url=base_url) as agent:
        for step in driving:
            agent.dispatch(step["tool"], step["args"])
        return _server_error(agent)


def verify(
    agent: BrowserAgent,
    run_dir: str,
    base_url: str,
    confirmations_wanted: int,
) -> VerifyResult:
    driving = [
        {"tool": a.tool, "args": a.args}
        for a in agent.actions
        if a.tool in DRIVING_TOOLS
    ]

    # Evidence from the original run.
    original_failure = _server_error(agent)
    if original_failure is None:
        return VerifyResult(False, 0, 0, None, driving)

    # Determinism: replay the driving sequence N times.
    confirmations = 1  # the original run counts as the first confirmation
    attempts = 1
    failing_entry = original_failure
    for i in range(max(0, confirmations_wanted - 1)):
        attempts += 1
        entry = _replay_once(driving, run_dir=f"{run_dir}/replay_{i+1}", base_url=base_url)
        if entry is not None:
            confirmations += 1
            failing_entry = entry

    verified = confirmations >= confirmations_wanted
    return VerifyResult(verified, confirmations, attempts, failing_entry, driving)
