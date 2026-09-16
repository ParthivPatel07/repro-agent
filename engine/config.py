"""Environment-driven config. Secrets come from the environment / .env, never
hardcoded. See .env.example.

Everything model-related is here so that switching model, effort, or endpoint is
a .env edit; engine/claude.py is the only code that consumes these."""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from dotenv import load_dotenv

from .claude import DEFAULT_MODEL

load_dotenv()  # load .env if present


def _flag(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


@dataclass(frozen=True)
class Config:
    database_url: str
    anthropic_api_key: str
    anthropic_base_url: Optional[str]
    model: str
    effort: str            # low | medium | high | xhigh | max
    thinking: bool         # adaptive thinking on/off
    fallbacks: bool        # server-side refusal fallback
    max_tokens: int        # per-turn response budget
    request_timeout: float
    max_retries: int
    max_agent_steps: int
    reproduce_confirmations: int  # how many times to re-confirm the failure

    @staticmethod
    def load() -> "Config":
        return Config(
            database_url=os.environ.get(
                "DATABASE_URL", "postgresql://repro:repro_local_dev@localhost:5432/repro"
            ),
            # Read from env; the SDK also resolves ANTHROPIC_AUTH_TOKEN and
            # `ant auth login` profiles on its own, so an empty value here is
            # not automatically an error — ClaudeClient.preflight() decides.
            anthropic_api_key=os.environ.get("ANTHROPIC_API_KEY", ""),
            anthropic_base_url=os.environ.get("ANTHROPIC_BASE_URL") or None,
            model=os.environ.get("REPRO_MODEL", DEFAULT_MODEL),
            effort=os.environ.get("REPRO_EFFORT", "high"),
            thinking=_flag("REPRO_THINKING", True),
            fallbacks=_flag("REPRO_FALLBACKS", True),
            max_tokens=int(os.environ.get("REPRO_MAX_TOKENS", "8000")),
            request_timeout=float(os.environ.get("REPRO_TIMEOUT", "600")),
            max_retries=int(os.environ.get("REPRO_MAX_RETRIES", "2")),
            max_agent_steps=int(os.environ.get("REPRO_MAX_STEPS", "24")),
            reproduce_confirmations=int(os.environ.get("REPRO_CONFIRMATIONS", "3")),
        )
