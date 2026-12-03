"""AI provider abstraction.

The default provider is ``none``: CIA never contacts an AI service unless the user explicitly sets
``ai.enabled: true`` and ``ai.provider`` AND confirms each transmission. A Claude Code subscription does
NOT give this application API access; an Anthropic API key (or ``ant auth login`` profile) is needed.

New providers: subclass ``AIProvider`` and register it in ``PROVIDERS``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any

from cia.core.config import CIASettings


@dataclass
class AIResult:
    ok: bool
    text: str = ""
    model: str | None = None
    stop_reason: str | None = None
    error: str | None = None
    usage: dict[str, Any] = field(default_factory=dict)
    refused: bool = False
    fallback_used: bool = False


class AIProvider:
    name = "base"

    def __init__(self, settings: CIASettings) -> None:
        self.settings = settings

    def availability(self) -> tuple[bool, str]:  # pragma: no cover - interface
        raise NotImplementedError

    def destination(self) -> str:
        return "(none)"

    def analyze(self, system: str, content: str) -> AIResult:  # pragma: no cover - interface
        raise NotImplementedError


class NullProvider(AIProvider):
    name = "none"

    def availability(self) -> tuple[bool, str]:
        return False, "AI provider is 'none' (default). Set ai.enabled: true and ai.provider: anthropic to enable it."

    def analyze(self, system: str, content: str) -> AIResult:
        return AIResult(ok=False, error="AI provider disabled")


class AnthropicProvider(AIProvider):
    """Claude via the official ``anthropic`` Python SDK (optional dependency: requirements-ai.txt)."""

    name = "anthropic"

    def _sdk(self):
        import anthropic  # optional dependency

        return anthropic

    def destination(self) -> str:
        return self.settings.ai.api_base_url

    def availability(self) -> tuple[bool, str]:
        try:
            self._sdk()
        except ImportError:
            return False, "the 'anthropic' package is not installed (pip install -r requirements-ai.txt)"
        env = self.settings.ai.api_key_env
        if env != "ANTHROPIC_API_KEY" and not os.environ.get(env):
            return False, f"environment variable {env} is not set"
        return True, f"Anthropic API ({self.settings.ai.model}) via {self.destination()}"

    def _client(self):
        anthropic = self._sdk()
        kwargs: dict[str, Any] = {"max_retries": 2, "timeout": 600.0}
        env = self.settings.ai.api_key_env
        if env != "ANTHROPIC_API_KEY":
            kwargs["api_key"] = os.environ.get(env)
        if self.settings.ai.api_base_url and self.settings.ai.api_base_url.rstrip("/") != "https://api.anthropic.com":
            kwargs["base_url"] = self.settings.ai.api_base_url
        # Without an explicit key the SDK resolves ANTHROPIC_API_KEY / ANTHROPIC_AUTH_TOKEN / an `ant auth login` profile.
        return anthropic.Anthropic(**kwargs)

    def analyze(self, system: str, content: str) -> AIResult:
        anthropic = self._sdk()
        ai = self.settings.ai
        params: dict[str, Any] = {
            "model": ai.model,
            "max_tokens": ai.max_output_tokens,
            "system": system,
            "messages": [{"role": "user", "content": content}],
            "output_config": {"effort": ai.effort},
        }
        if ai.use_refusal_fallbacks:
            params["betas"] = ["server-side-fallback-2026-07-01"]
            params["fallbacks"] = "default"
        try:
            client = self._client()
            resp = client.beta.messages.create(**params)
        except anthropic.AuthenticationError:
            return AIResult(ok=False, error="authentication failed: no valid Anthropic credential (API key or ant auth profile)")
        except anthropic.PermissionDeniedError as exc:
            return AIResult(ok=False, error=f"permission denied: {exc.message}")
        except anthropic.NotFoundError as exc:
            return AIResult(ok=False, error=f"model or endpoint not found: {exc.message}")
        except anthropic.RateLimitError:
            return AIResult(ok=False, error="rate limited by the API; try again later")
        except anthropic.BadRequestError as exc:
            return AIResult(ok=False, error=f"request rejected: {exc.message}")
        except anthropic.APIStatusError as exc:
            return AIResult(ok=False, error=f"API error {exc.status_code}: {exc.message}")
        except anthropic.APIConnectionError:
            return AIResult(ok=False, error="network error: the API could not be reached")
        usage = {}
        u = getattr(resp, "usage", None)
        if u is not None:
            usage = {"input_tokens": getattr(u, "input_tokens", None), "output_tokens": getattr(u, "output_tokens", None)}
            iterations = getattr(u, "iterations", None) or []
        else:
            iterations = []
        fallback_used = any(getattr(it, "type", "") == "fallback_message" for it in iterations)
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            cat = getattr(details, "category", None) if details else None
            return AIResult(ok=False, refused=True, model=resp.model, stop_reason="refusal", usage=usage,
                            error=f"the model declined the request (category: {cat})", fallback_used=fallback_used)
        text = "".join(getattr(b, "text", "") for b in resp.content if getattr(b, "type", "") == "text")
        return AIResult(ok=True, text=text, model=resp.model, stop_reason=resp.stop_reason, usage=usage, fallback_used=fallback_used)


PROVIDERS: dict[str, type[AIProvider]] = {"none": NullProvider, "anthropic": AnthropicProvider}


def get_provider(settings: CIASettings) -> AIProvider:
    if not settings.ai.enabled:
        return NullProvider(settings)
    cls = PROVIDERS.get(settings.ai.provider.lower(), NullProvider)
    return cls(settings)
