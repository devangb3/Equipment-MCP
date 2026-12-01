"""Model provider selection and bounded, per-request failover."""

import logging
import os
from dataclasses import dataclass, field

import httpx

from .foundry import Foundry
from .openrouter import OpenRouter
from .provider import AgentError, Item, Provider, ProviderUnavailable, Respond

logger = logging.getLogger("equipment.providers")


def transient(error: Exception) -> bool:
    """Fail over on transport failures, throttling, request timeout, and server errors."""
    if isinstance(error, (httpx.TransportError, ProviderUnavailable)):
        return True
    return isinstance(error, httpx.HTTPStatusError) and (
        error.response.status_code in (408, 429)
        or 500 <= error.response.status_code < 600
    )


@dataclass
class Failover(Provider):
    """Switch once per agent request; never retry an MCP action or restart its loop."""

    primary: Respond
    fallback: Respond
    using_fallback: bool = field(default=False, init=False)

    async def respond(
        self, instructions: str, history: list[Item], tools: list[Item]
    ) -> list[Item]:
        if not self.using_fallback:
            try:
                return await self.primary(instructions, history, tools)
            except (httpx.HTTPError, AgentError) as error:
                if not transient(error):
                    raise
                self.using_fallback = True
                logger.warning(
                    "Primary model unavailable; switching to configured OpenRouter fallback."
                )
        try:
            return await self.fallback(instructions, history, tools)
        except (httpx.HTTPError, AgentError) as error:
            if not transient(error):
                raise
            raise AgentError("Configured fallback model is unavailable.") from None


async def respond_with_openrouter(
    instructions: str, history: list[Item], tools: list[Item]
) -> list[Item]:
    return await OpenRouter.from_env().respond(instructions, history, tools)


def configured_model() -> Provider:
    """Use OpenRouter directly or as the fallback for Foundry."""
    provider = os.getenv("MODEL_PROVIDER", "foundry").strip().casefold()
    if provider == "openrouter":
        return OpenRouter.from_env()
    if provider == "foundry":
        return Failover(Foundry.from_env().respond, respond_with_openrouter)
    raise ValueError("MODEL_PROVIDER must be foundry or openrouter.")
