"""
repro-agent CLI. The simplest way to drive the whole loop.

  python cli.py reproduce \\
      --url http://localhost:8080 \\
      --title "Checkout 500 on unknown state" \\
      --bug "On the checkout shipping step, entering a state that is not a standard US state (or leaving it blank) and clicking Continue returns HTTP 500 instead of proceeding to payment."

  python cli.py show-test        # print the most recently generated test
  python cli.py run-test <path>  # run a generated regression test with pytest
"""
from __future__ import annotations

import argparse
import subprocess
import sys

from engine.config import Config
from engine.pipeline import run_pipeline


def cmd_reproduce(args: argparse.Namespace) -> int:
    cfg = Config.load()
    print(f"→ reproducing on {args.url} with {cfg.model}")
    result = run_pipeline(
        cfg=cfg,
        target_url=args.url,
        bug_title=args.title,
        bug_description=args.bug,
        headless=not args.headed,
    )
    print()
    print(f"run id:        {result.run_id}")
    print(f"model said:    reproduced={result.reproduced}")
    print(f"verified:      {result.verified} "
          f"({result.confirmations}/{result.attempts} deterministic replays failed)")
    print(f"summary:       {result.summary}")
    if result.failing_entry:
        fe = result.failing_entry
        print(f"failing call:  {fe.get('status')} {fe.get('method')} {fe.get('url')}")
    if result.test_path:
        print(f"regression test written to: {result.test_path}")
        print(f"  run it with: python cli.py run-test {result.test_path}")
    else:
        print("no regression test generated (bug not verified).")
    print(f"evidence in:   {result.run_dir}/")
    return 0 if result.verified else 2


def cmd_run_test(args: argparse.Namespace) -> int:
    print(f"→ pytest {args.path}")
    proc = subprocess.run([sys.executable, "-m", "pytest", "-q", args.path])
    return proc.returncode


def main() -> int:
    p = argparse.ArgumentParser(prog="repro-agent")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("reproduce", help="reproduce a bug and generate a regression test")
    r.add_argument("--url", required=True, help="target app base URL")
    r.add_argument("--title", required=True)
    r.add_argument("--bug", required=True, help="natural-language bug report")
    r.add_argument("--headed", action="store_true", help="show the browser window")
    r.set_defaults(func=cmd_reproduce)

    t = sub.add_parser("run-test", help="run a generated regression test with pytest")
    t.add_argument("path")
    t.set_defaults(func=cmd_run_test)

    args = p.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
