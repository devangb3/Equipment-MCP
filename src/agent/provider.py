"""Shared model provider contract and Responses API types."""

from abc import abstractmethod
from collections.abc import Awaitable, Callable
from typing import Protocol

from pydantic import BaseModel

type Item = dict[str, object]
type Respond = Callable[[str, list[Item], list[Item]], Awaitable[list[Item]]]


class AgentError(RuntimeError):
    """The agent could not produce a grounded decision."""


class ProviderUnavailable(AgentError):
    """The provider could not be reached; a configured alternative may be tried."""


class Response(BaseModel):
    status: str
    output: list[Item]


class Provider(Protocol):
    """Produce the next model output from the current conversation and tool definitions."""

    @abstractmethod
    async def respond(
        self, instructions: str, history: list[Item], tools: list[Item]
    ) -> list[Item]: ...


def message_text(output: list[Item]) -> str:
    parts = [
        part["text"]
        for item in output
        if item.get("type") == "message"
        and isinstance(content := item.get("content"), list)
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "output_text"
        and isinstance(part.get("text"), str)
    ]
    if not (text := "\n".join(parts).strip()):
        raise AgentError("The model returned no response text.")
    return text
