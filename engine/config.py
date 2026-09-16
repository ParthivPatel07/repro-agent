"""Environment-driven config. Secrets come from the environment / .env, never
hardcoded. See .env.example."""
from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()  # load .env if present


@dataclass(frozen=True)
class Config:
    database_url: str
    anthropic_api_key: str
    model: str
    max_agent_steps: int
    reproduce_confirmations: int  # how many times to re-confirm the failure

    @staticmethod
    def load() -> "Config":
        return Config(
            database_url=os.environ.get(
                "DATABASE_URL", "postgresql://repro:repro_local_dev@localhost:5432/repro"
            ),
            # Read from env; the SDK also picks up ANTHROPIC_API_KEY on its own,
            # but we surface it here so the CLI can fail early with a clear message.
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            model=os.environ.get("REPRO_MODEL", "claude-opus-4-8"),
            max_agent_steps=int(os.environ.get("REPRO_MAX_STEPS", "24")),
            reproduce_confirmations=int(os.environ.get("REPRO_CONFIRMATIONS", "3")),
        )
