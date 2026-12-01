"""OpenRouter routing and bounded, per-request provider failover."""

import logging
import os
from dataclasses import dataclass, field

import httpx
from pydantic import ValidationError

from equipment_telemetry import operation, record_value

from .foundry import AgentError, Foundry, Item, ProviderUnavailable, Response
from .refinement import Respond

logger = logging.getLogger("equipment.providers")

OPENROUTER_MODEL = "anthropic/claude-sonnet-5.5"  # Set your tool-capable OpenRouter model slug here.


def portable_history(history: list[Item]) -> list[Item]:
    """Keep public messages and tool observations; omit provider-private reasoning/IDs."""
    result: list[Item] = []
    for item in history:
        kind = item.get("type")
        if kind == "reasoning":
            continue
        if kind == "function_call":
            fields = ("type", "call_id", "name", "arguments")
        elif kind == "function_call_output":
            fields = ("type", "call_id", "output")
        elif kind == "message" or (kind is None and "role" in item):
            fields = ("role", "content")
            content = item.get("content")
            if isinstance(content, list):
                # Responses messages contain text blocks with provider-specific metadata.
                parts = [
                    part["text"]
                    for part in content
                    if isinstance(part, dict) and isinstance(part.get("text"), str)
                ]
                result.append(
                    {"role": item.get("role", "assistant"), "content": "\n".join(parts)}
                )
                continue
        else:
            raise AgentError("Unsupported item in model conversation history.")
        result.append({key: item[key] for key in fields if key in item})
    return result


@dataclass(frozen=True)
class OpenRouter:
    model: str
    key: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "OpenRouter":
        key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise ValueError("Set OPENROUTER_API_KEY in .env using .env.example.")
        model = OPENROUTER_MODEL.strip()
        if not model:
            raise ValueError("Set OPENROUTER_MODEL in src/agent/providers.py.")
        return cls(model, key)

    async def respond(
        self, instructions: str, history: list[Item], tools: list[Item]
    ) -> list[Item]:
        with operation("openrouter.respond", "LLM", attributes={"llm.model_name": self.model}) as span:
            body = {
                "model": self.model,
                "instructions": instructions,
                "input": portable_history(history),
                "tools": tools,
                "parallel_tool_calls": False,
                "store": False,
            }
            if span.is_recording():
                record_value(span, "input", {
                    "instructions": instructions,
                    "input": [item for item in body["input"] if item.get("type") != "reasoning"],
                    "tools": tools,
                })
            async with httpx.AsyncClient(timeout=120) as client:
                response = await client.post(
                    "https://openrouter.ai/api/v1/responses",
                    json=body,
                    headers={"Authorization": f"Bearer {self.key}"},
                )
                response.raise_for_status()
            try:
                result = Response.model_validate_json(response.content)
            except ValidationError:
                raise AgentError(
                    "OpenRouter returned an invalid response envelope."
                ) from None
            if result.status != "completed" or not result.output:
                raise AgentError(
                    "OpenRouter did not return a completed, nonempty response."
                )
            if span.is_recording():
                record_value(span, "output", [item for item in result.output if item.get("type") != "reasoning"])
            return result.output


def transient(error: Exception) -> bool:
    """Fail over on transport failures, throttling, request timeout, and server errors."""
    if isinstance(error, (httpx.TransportError, ProviderUnavailable)):
        return True
    return isinstance(error, httpx.HTTPStatusError) and (
        error.response.status_code in (408, 429)
        or 500 <= error.response.status_code < 600
    )


@dataclass
class Failover:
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


async def openrouter_fallback(
    instructions: str, history: list[Item], tools: list[Item]
) -> list[Item]:
    return await OpenRouter.from_env().respond(instructions, history, tools)


def configured_model() -> OpenRouter | Failover:
    """Use OpenRouter directly or as the fallback for Foundry."""
    provider = os.getenv("MODEL_PROVIDER", "foundry").strip().casefold()
    if provider == "openrouter":
        return OpenRouter.from_env()
    if provider == "foundry":
        return Failover(Foundry.from_env().respond, openrouter_fallback)
    raise ValueError("MODEL_PROVIDER must be foundry or openrouter.")
