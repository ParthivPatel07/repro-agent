"""
The single seam between repro-agent and Claude.

Every model call in this codebase goes through ClaudeClient. There is no model
to host: requests go to the Claude API over HTTPS with a key from the
environment (or an `ant auth login` profile). Keeping the seam in one class
means the key is read once, the model/effort/thinking settings live in one
place, token spend is accounted for in one place, and every API failure becomes
one exception type with an actionable message.

Changing model, effort, thinking, or pointing at a gateway is a config change
(see engine/config.py and .env.example), not a code change.
"""
from __future__ import annotations

from dataclasses import dataclass, asdict
from typing import Any, Optional

import anthropic

DEFAULT_MODEL = "claude-opus-5"

# Above this many max_tokens the SDK wants streaming, otherwise a long response
# can outlive the HTTP timeout. The wrapper switches automatically.
STREAM_OVER_MAX_TOKENS = 16_000

# Server-side refusal fallback: if a safety classifier declines the request, the
# API re-runs it on a fallback model inside the same call instead of returning a
# dead turn. Only available on these models.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = ("claude-opus-5", "claude-fable-5", "claude-mythos-5")

# Indicative list prices, USD per million tokens, for the run cost line the CLI
# prints. Not billing-accurate — check anthropic.com/pricing for the real rates.
PRICE_PER_MTOK = {
    "claude-opus-5": (5.00, 25.00),
    "claude-opus-4-8": (5.00, 25.00),
    "claude-fable-5": (10.00, 50.00),
    "claude-sonnet-5": (2.00, 10.00),
    "claude-haiku-4-5": (1.00, 5.00),
}

CREDENTIAL_HELP = (
    "No Anthropic credentials found. Put ANTHROPIC_API_KEY in .env "
    "(see .env.example), export it in your shell, or run `ant auth login`."
)


class ClaudeError(RuntimeError):
    """Anything that went wrong talking to Claude, with a message worth showing
    to a human. Callers do not need to know the SDK's exception hierarchy."""


@dataclass
class Usage:
    """Token spend across every call this client has made."""
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0
    cache_creation_input_tokens: int = 0

    def add(self, usage: Any) -> None:
        self.requests += 1
        self.input_tokens += getattr(usage, "input_tokens", 0) or 0
        self.output_tokens += getattr(usage, "output_tokens", 0) or 0
        self.cache_read_input_tokens += getattr(usage, "cache_read_input_tokens", 0) or 0
        self.cache_creation_input_tokens += (
            getattr(usage, "cache_creation_input_tokens", 0) or 0
        )

    def cost_usd(self, model: str) -> Optional[float]:
        price = PRICE_PER_MTOK.get(model)
        if price is None:
            return None
        in_rate, out_rate = price
        billable_in = self.input_tokens + self.cache_creation_input_tokens
        return (billable_in * in_rate + self.output_tokens * out_rate) / 1_000_000

    def as_dict(self, model: Optional[str] = None) -> dict:
        d = asdict(self)
        if model:
            d["model"] = model
            cost = self.cost_usd(model)
            if cost is not None:
                d["estimated_cost_usd"] = round(cost, 4)
        return d


class ClaudeClient:
    """Thin wrapper over anthropic.Anthropic with this project's defaults baked
    in: adaptive thinking, an effort level, refusal fallbacks where available,
    automatic streaming for large responses, and running token accounting."""

    def __init__(
        self,
        *,
        api_key: str = "",
        model: str = DEFAULT_MODEL,
        effort: str = "high",
        max_tokens: int = 8000,
        thinking: bool = True,
        fallbacks: bool = True,
        base_url: Optional[str] = None,
        timeout: float = 600.0,
        max_retries: int = 2,
    ) -> None:
        self.model = model
        self.effort = effort
        self.max_tokens = max_tokens
        self.thinking = thinking
        self.fallbacks = fallbacks
        self.usage = Usage()

        # An empty api_key is not "no credentials": the SDK also resolves
        # ANTHROPIC_AUTH_TOKEN and `ant auth login` profiles on its own. Only
        # pass the key when we actually have one, and let auth failures surface
        # at call time with CREDENTIAL_HELP.
        opts: dict = {"timeout": timeout, "max_retries": max_retries}
        if api_key:
            opts["api_key"] = api_key
        if base_url:
            opts["base_url"] = base_url
        self._client = anthropic.Anthropic(**opts)

    @classmethod
    def from_config(cls, cfg) -> "ClaudeClient":
        return cls(
            api_key=cfg.anthropic_api_key,
            model=cfg.model,
            effort=cfg.effort,
            max_tokens=cfg.max_tokens,
            thinking=cfg.thinking,
            fallbacks=cfg.fallbacks,
            base_url=cfg.anthropic_base_url,
            timeout=cfg.request_timeout,
            max_retries=cfg.max_retries,
        )

    # ---------------------------------------------------------------- calls

    def preflight(self) -> dict:
        """One cheap call that proves the key works and the model is reachable
        before we spend time launching a browser. Returns basic model info."""
        try:
            info = self._client.models.retrieve(self.model)
        except anthropic.APIError as e:
            raise self._translate(e) from e
        return {
            "id": info.id,
            "display_name": getattr(info, "display_name", None),
            "max_input_tokens": getattr(info, "max_input_tokens", None),
        }

    def complete(
        self,
        *,
        system: str,
        messages: list[dict],
        tools: Optional[list[dict]] = None,
        max_tokens: Optional[int] = None,
        tool_choice: Optional[dict] = None,
    ) -> Any:
        """One turn. Returns the SDK Message; raises ClaudeError on failure or
        on a safety refusal that the fallback chain could not rescue."""
        budget = max_tokens or self.max_tokens
        params: dict = {
            "model": self.model,
            "max_tokens": budget,
            "system": system,
            "messages": messages,
        }
        if tools:
            params["tools"] = tools
        if tool_choice:
            params["tool_choice"] = tool_choice
        if self.thinking:
            params["thinking"] = {"type": "adaptive"}
        if self.effort:
            params["output_config"] = {"effort": self.effort}

        use_fallbacks = self.fallbacks and self.model in FALLBACK_MODELS
        if use_fallbacks:
            params["betas"] = [FALLBACK_BETA]
            params["fallbacks"] = "default"
        api = self._client.beta.messages if use_fallbacks else self._client.messages

        try:
            if budget >= STREAM_OVER_MAX_TOKENS:
                with api.stream(**params) as stream:
                    response = stream.get_final_message()
            else:
                response = api.create(**params)
        except anthropic.APIError as e:
            raise self._translate(e) from e

        self.usage.add(response.usage)

        if response.stop_reason == "refusal":
            details = getattr(response, "stop_details", None)
            category = getattr(details, "category", None) or "unspecified"
            raise ClaudeError(
                f"Claude declined this request (category: {category}). "
                "Rephrase the bug report, or check that the target app and "
                "steps are ones you are authorized to test."
            )
        return response

    # ---------------------------------------------------------------- errors

    @staticmethod
    def _translate(e: anthropic.APIError) -> ClaudeError:
        """Map the SDK's exception hierarchy onto one actionable message. Most
        specific first — a single broad handler would lose the difference
        between 'wrong key' and 'retry in a minute'."""
        if isinstance(e, anthropic.AuthenticationError):
            return ClaudeError(CREDENTIAL_HELP)
        if isinstance(e, anthropic.PermissionDeniedError):
            return ClaudeError(
                "This Anthropic key is not permitted to make that call "
                f"(model: {getattr(e, 'message', e)})."
            )
        if isinstance(e, anthropic.NotFoundError):
            return ClaudeError(
                f"Model not found or not enabled for this key. Set REPRO_MODEL "
                f"to a model you have access to. ({getattr(e, 'message', e)})"
            )
        if isinstance(e, anthropic.RateLimitError):
            retry_after = "60"
            response = getattr(e, "response", None)
            if response is not None:
                retry_after = response.headers.get("retry-after", "60")
            return ClaudeError(
                f"Rate limited by the Claude API; retry after {retry_after}s."
            )
        if isinstance(e, anthropic.BadRequestError):
            return ClaudeError(f"Claude rejected the request: {getattr(e, 'message', e)}")
        if isinstance(e, anthropic.APIStatusError):
            return ClaudeError(
                f"Claude API error {e.status_code}: {getattr(e, 'message', e)}"
            )
        if isinstance(e, anthropic.APIConnectionError):
            return ClaudeError(
                "Could not reach the Claude API. Check network access "
                "(and ANTHROPIC_BASE_URL if you set one)."
            )
        return ClaudeError(f"Claude call failed: {e}")
