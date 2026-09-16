"""
Verification layer: decides whether the bug was *actually* reproduced, rather
than trusting the model's word.

The unit of judgment is a RunSignature (see engine/signature.py) — the full
observable result of executing a driving sequence, not just "did a 5xx appear".
Three checks, in order:

1. Replay determinism. Replay only the driving actions (navigation, clicks,
   typing) in a fresh browser N times and require every replay to produce the
   *identical* signature. A flow that is not stable against itself cannot be
   used to judge anything, so it is rejected before any verdict is reached.

2. Failure identity. Whatever failure the signature shows must be the *same*
   failure every time — same method, same normalized route, same status. The
   previous implementation asked only "was there any response >= 500?", so a
   replay that 500'd on an unrelated endpoint counted as a confirmation of a
   different bug.

3. Evidence. For the single-build case, the failure must be present in the
   stable signature at all.

The exploratory run is deliberately NOT counted as a confirmation. It executed a
different action list (it includes the model's observation steps and whatever
dead ends it explored), so treating it as replay 1 of N inflated the confidence
number by one run that was never a replay of the sequence being verified.

differential_verify() is the merge-gate form: run the same sequence against two
builds, require each side stable on its own, and decide from the structural diff
between them. That reaches wrong values and wrong state, which return 200 on
both sides and are invisible to a status-only oracle.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from .browser_agent import BrowserAgent
from .signature import RunSignature, stable

# Actions that actually drive the app forward (vs. observe it). Only these are
# replayed and only these become the regression test.
DRIVING_TOOLS = {"open_url", "click", "type", "select", "upload_file", "wait"}


@dataclass
class VerifyResult:
    verified: bool
    confirmations: int          # how many replays produced the identical signature
    attempts: int               # how many replays were run
    failing_entry: Optional[dict]
    driving_actions: list[dict]  # the minimal step sequence that triggers it
    signature: Optional[dict] = None   # the stable signature, serialized
    reason: str = ""                   # why it failed to verify, when it did


@dataclass
class DifferentialResult:
    """Merge-gate verdict: did this sequence behave differently on two builds?"""
    discriminates: bool
    base_stable: bool
    head_stable: bool
    diff: dict = field(default_factory=dict)
    base_signature: Optional[dict] = None
    head_signature: Optional[dict] = None
    reason: str = ""


def driving_actions(agent: BrowserAgent) -> list[dict]:
    return [
        {"tool": a.tool, "args": a.args}
        for a in agent.actions
        if a.tool in DRIVING_TOOLS
    ]


def _replay_once(driving: list[dict], run_dir: str, base_url: str,
                 headless: bool = True) -> RunSignature:
    """Replay the driving actions in a fresh browser and fingerprint the result.

    Fresh matters: a new Playwright, a new browser, a new context, so cookies
    and localStorage never carry between replays. Session state leaking across
    runs is the most common source of a 'reproduction' that only works the
    second time."""
    with BrowserAgent(run_dir=run_dir, base_url=base_url, headless=headless) as agent:
        for step in driving:
            agent.dispatch(step["tool"], step["args"])
        return agent.signature()


def _failure_of(sig: RunSignature) -> Optional[dict]:
    errors = sig.server_errors()
    if not errors:
        return None
    method, path, status = errors[-1]
    return {"method": method, "url": path, "status": status}


def verify(
    agent: BrowserAgent,
    run_dir: str,
    base_url: str,
    confirmations_wanted: int,
    headless: bool = True,
) -> VerifyResult:
    """Single-build verification: is this a real, deterministic failure?"""
    driving = driving_actions(agent)
    if not driving:
        return VerifyResult(False, 0, 0, None, driving, None,
                            "the model took no driving actions to replay")

    # Every confirmation is a real replay of the minimal sequence. The
    # exploratory run is evidence that something happened, not a replay.
    attempts = max(1, confirmations_wanted)
    signatures: list[RunSignature] = []
    for i in range(attempts):
        signatures.append(
            _replay_once(driving, run_dir=f"{run_dir}/replay_{i + 1}",
                         base_url=base_url, headless=headless)
        )

    if not stable(signatures):
        digests = sorted({s.digest() for s in signatures})
        return VerifyResult(
            False, 0, attempts, None, driving,
            signatures[0].to_dict(),
            f"flow is not deterministic: {len(digests)} distinct signatures "
            f"across {attempts} replays ({', '.join(digests)})",
        )

    sig = signatures[0]
    failure = _failure_of(sig)
    if failure is None:
        return VerifyResult(
            False, attempts, attempts, None, driving, sig.to_dict(),
            "replays were deterministic but showed no server error; the "
            "sequence reproduces a working flow, not the reported bug",
        )

    return VerifyResult(True, attempts, attempts, failure, driving, sig.to_dict(), "")


def differential_verify(
    driving: list[dict],
    run_dir: str,
    base_url: str,
    head_url: str,
    confirmations_wanted: int = 2,
    headless: bool = True,
) -> DifferentialResult:
    """Merge-gate verification: run the same sequence against two deployments
    and require it to *discriminate* between them.

    This is the check that makes a fix provable. A PR claiming to fix a bug must
    produce a sequence that behaves one way on base and another way on head —
    otherwise the fix changed nothing observable and the gate fails. Each side
    must also be stable on its own, or the diff is measuring flakiness."""
    if not driving:
        return DifferentialResult(False, False, False, {}, None, None,
                                  "no driving actions to replay")

    def _side(url: str, tag: str) -> list[RunSignature]:
        return [
            _replay_once(driving, run_dir=f"{run_dir}/{tag}_{i + 1}",
                         base_url=url, headless=headless)
            for i in range(max(1, confirmations_wanted))
        ]

    base_sigs = _side(base_url, "base")
    head_sigs = _side(head_url, "head")
    base_ok, head_ok = stable(base_sigs), stable(head_sigs)

    if not (base_ok and head_ok):
        unstable = ", ".join(
            side for side, ok in (("base", base_ok), ("head", head_ok)) if not ok
        )
        return DifferentialResult(
            False, base_ok, head_ok, {},
            base_sigs[0].to_dict(), head_sigs[0].to_dict(),
            f"cannot judge: {unstable} is not deterministic across replays",
        )

    diff = base_sigs[0].diff(head_sigs[0])
    return DifferentialResult(
        discriminates=bool(diff),
        base_stable=True,
        head_stable=True,
        diff=diff,
        base_signature=base_sigs[0].to_dict(),
        head_signature=head_sigs[0].to_dict(),
        reason="" if diff else (
            "the sequence behaves identically on both builds, so it does not "
            "demonstrate that anything was fixed"
        ),
    )
