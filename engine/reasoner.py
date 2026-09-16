"""
The AI reasoning layer. Claude drives the browser through the structured action
tools to reproduce a described bug. This is a manual tool-use loop (rather than
the SDK tool runner) so the harness can execute each browser action itself,
record it and its evidence, and stop the moment the model reports the bug
reproduced.

The model call itself goes through engine.claude.ClaudeClient — model, effort,
thinking and error handling live there, not here. The model only ever emits
structured tool calls; the deterministic BrowserAgent performs them.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable, Optional

from .browser_agent import BrowserAgent
from .claude import ClaudeClient
from .tools import BROWSER_TOOLS

SYSTEM_PROMPT = """\
You are a bug reproduction agent. You are given a web application base URL and a \
natural-language bug report. Your job is to drive a real browser, using only the \
provided tools, to reproduce the described failure.

How to work:
- Start by opening the relevant page and using inspect_dom to see the controls \
available. Choose selectors from the ids/names it reports.
- Take the concrete steps a user would take to hit the bug. Fill forms with \
realistic values, but follow any specific conditions named in the bug report \
(for example a particular field left blank or an unusual value).
- After an action that you expect to trigger the failure, call read_network to \
check for a response with status >= 500, and read_console for errors. Take a \
screenshot as evidence when you see the failure.
- The failure is confirmed when you have concrete evidence: a 5xx status on the \
relevant request, or the exact symptom described in the report.
- When confirmed, call report_reproduced with reproduced=true and a summary that \
names the status code, the endpoint, and what the user did to trigger it.
- If after a genuine, thorough attempt the failure does not occur, call \
report_reproduced with reproduced=false and explain what you observed instead.

Be efficient and deliberate. Do not narrate at length. Prefer acting over \
explaining. Do not call report_reproduced until you actually have the evidence."""


@dataclass
class ReasonResult:
    reproduced: bool
    summary: str
    steps: int
    stopped_reason: str  # "reported" | "max_steps" | "end_turn"


def reproduce(
    claude: ClaudeClient,
    agent: BrowserAgent,
    bug_title: str,
    bug_description: str,
    max_steps: int,
    on_action: Optional[Callable[[str, dict, dict], None]] = None,
) -> ReasonResult:
    """Run the agentic loop. on_action(tool, args, result) is called after each
    executed browser action so the caller can persist it."""
    user_msg = (
        f"App base URL: {agent.base_url}\n\n"
        f"Bug title: {bug_title}\n"
        f"Bug report: {bug_description}\n\n"
        "Reproduce this failure in the browser."
    )
    messages: list[dict] = [{"role": "user", "content": user_msg}]

    steps = 0
    for _ in range(max_steps):
        response = claude.complete(
            system=SYSTEM_PROMPT,
            messages=messages,
            tools=BROWSER_TOOLS,
        )
        messages.append({"role": "assistant", "content": response.content})

        tool_uses = [b for b in response.content if b.type == "tool_use"]
        if not tool_uses:
            # The model produced only text/thinking and took no action.
            if response.stop_reason == "end_turn":
                return ReasonResult(False, "Model ended without reporting a result.",
                                    steps, "end_turn")
            # Otherwise (typically max_tokens: it spent the whole budget
            # thinking) we must nudge with a USER turn. Looping straight back
            # would leave an assistant message last, which is a prefill - and
            # prefill is rejected with a 400 on every current model.
            messages.append({
                "role": "user",
                "content": (
                    f"That turn ended early (stop_reason: {response.stop_reason}) "
                    "without a tool call. Take the next concrete action now: call "
                    "a browser tool, or call report_reproduced if you already have "
                    "the evidence."
                ),
            })
            continue

        tool_results = []
        for tu in tool_uses:
            steps += 1
            if tu.name == "report_reproduced":
                summary = tu.input.get("summary", "")
                reproduced = bool(tu.input.get("reproduced", False))
                if on_action:
                    on_action(tu.name, dict(tu.input), {"ok": True})
                return ReasonResult(reproduced, summary, steps, "reported")

            result = agent.dispatch(tu.name, dict(tu.input))
            if on_action:
                on_action(tu.name, dict(tu.input), result)
            tool_results.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tu.id,
                    "content": json.dumps(result)[:6000],
                    "is_error": not result.get("ok", True),
                }
                
            )
        messages.append({"role": "user", "content": tool_results})

    return ReasonResult(False, "Reached step limit without confirming the bug.",
                        steps, "max_steps")
