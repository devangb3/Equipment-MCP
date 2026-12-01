"""Handle one equipment request through Foundry and a running MCP server."""

import argparse
import asyncio

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from equipment_telemetry import configure, operation, record_value

from .client import bind_call, discover
from .config import DEFAULT_MAX_REVISIONS, DEFAULT_MAX_TURNS
from .loop import run_agent_loop
from .provider import AgentError, Respond
from .providers import configured_model, respond_with_openrouter


async def run(
    url: str,
    employee_id: str,
    request: str,
    respond: Respond,
    *,
    summary_respond: Respond = respond_with_openrouter,
    max_turns: int = DEFAULT_MAX_TURNS,
    max_revisions: int = DEFAULT_MAX_REVISIONS,
) -> str:
    with operation("equipment.request", "AGENT") as span:
        record_value(span, "input", {"employee_id": employee_id, "request": request})
        async with (
            streamable_http_client(url) as (reader, writer, _),
            ClientSession(reader, writer) as session,
        ):
            await session.initialize()
            tools = await discover(session)
            answer = await run_agent_loop(
                employee_id,
                request,
                respond,
                tools,
                bind_call(session),
                summary_respond=summary_respond,
                max_turns=max_turns,
                max_revisions=max_revisions,
            )
            record_value(span, "output", answer)
            return answer


def describe_failure(error: Exception) -> str:
    if isinstance(error, ExceptionGroup):
        return "\n".join(describe_failure(cause) for cause in error.exceptions)
    if isinstance(error, httpx.ConnectError):
        return (
            "Could not connect to the equipment MCP server. "
            "Check --url or start the local server in another terminal with "
            "uv run --locked python -m server --database equipment.sqlite3"
        )
    return str(error) or type(error).__name__


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("employee_id")
    parser.add_argument("request")
    parser.add_argument("--url", default="http://127.0.0.1:43817/mcp")
    parser.add_argument(
        "--max-turns",
        type=int,
        default=DEFAULT_MAX_TURNS,
        help="maximum ReAct loop turns (default: %(default)s)",
    )
    parser.add_argument(
        "--max-revisions",
        type=int,
        default=DEFAULT_MAX_REVISIONS,
        help="maximum reflection rewrites (default: %(default)s)",
    )
    args = parser.parse_args()
    if args.max_turns < 1:
        parser.error("--max-turns must be a positive integer")
    if args.max_revisions < 0:
        parser.error("--max-revisions must be a non-negative integer")
    configure("equipment-agent")
    try:
        model = configured_model()
        answer = asyncio.run(
            run(
                args.url,
                args.employee_id,
                args.request,
                model.respond,
                max_turns=args.max_turns,
                max_revisions=args.max_revisions,
            )
        )
    except (ValueError, AgentError, httpx.HTTPError, ExceptionGroup) as error:
        parser.exit(1, f"Agent failed: {describe_failure(error)}\n")
    print(f"Final: {answer}")


if __name__ == "__main__":
    main()
