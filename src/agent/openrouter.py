"""OpenRouter Responses API client."""

import os
from dataclasses import dataclass, field

import httpx
from pydantic import ValidationError

from equipment_telemetry import operation, record_value

from .provider import AgentError, Item, Provider, Response

OPENROUTER_MODEL = "anthropic/claude-sonnet-5.5"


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
class OpenRouter(Provider):
    model: str
    key: str = field(repr=False)

    @classmethod
    def from_env(cls) -> "OpenRouter":
        key = os.getenv("OPENROUTER_API_KEY", "").strip()
        if not key:
            raise ValueError("Set OPENROUTER_API_KEY in .env using .env.example.")
        model = OPENROUTER_MODEL.strip()
        if not model:
            raise ValueError("Set OPENROUTER_MODEL in src/agent/openrouter.py.")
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
