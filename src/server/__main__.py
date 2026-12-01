import argparse
from contextlib import asynccontextmanager
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from opentelemetry.trace import SpanKind
from opentelemetry.trace.propagation.tracecontext import TraceContextTextMapPropagator
from starlette.applications import Starlette

from equipment_telemetry import configure, flush, operation, record_value

from .database import initialize
from .services import EquipmentRequests


class EquipmentMCP(FastMCP):
    def streamable_http_app(self) -> Starlette:
        app = super().streamable_http_app()
        lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def flush_on_shutdown(application: Starlette):
            try:
                async with lifespan(application) as state:
                    yield state
            finally:
                # Uvicorn can re-raise SIGTERM before Python runs atexit hooks.
                flush()

        app.router.lifespan_context = flush_on_shutdown
        return app

    async def call_tool(self, name: str, arguments: dict[str, object]):
        meta = self.get_context().request_context.meta
        carrier = (
            {
                key: value
                for key, value in (meta.model_extra or {}).items()
                if key in ("traceparent", "tracestate") and isinstance(value, str)
            }
            if meta
            else {}
        )
        parent = TraceContextTextMapPropagator().extract(carrier)
        with operation(
            "mcp.execute",
            "TOOL",
            kind=SpanKind.SERVER,
            parent=parent,
            attributes={"tool.name": name},
        ) as span:
            record_value(span, "input", arguments)
            result = await super().call_tool(name, arguments)
            # FastMCP returns both text blocks and a structured value for typed tools.
            record_value(span, "output", result[1] if isinstance(result, tuple) else result)
            return result


def create_server(requests: EquipmentRequests, port: int = 43817) -> FastMCP:
    mcp = EquipmentMCP("Equipment requests", port=port, stateless_http=True)
    mcp.tool(
        title="Look up employee equipment",
        description=(
            "Look up an employee by ID to see their current role, hire date, "
            "completed years of service, and assigned devices. Each device includes "
            "its issue date when known. An unknown ID returns an error."
        ),
    )(requests.get_employee_info)
    mcp.tool(
        title="Look up equipment policy by role",
        description=(
            "Use the employee's current role to look up covered items and their routine refresh intervals in calendar years."
            "For an individual employee's eligibility on a specific item, use check_request_eligibility."
        ),
    )(requests.get_policy_limits)
    mcp.tool(
        title="Preview equipment eligibility",
        description=(
            "Preview today's policy decision for one employee and item. Set intent "
            "from the employee's request, choosing routine, additional, broken, or "
            "unclear. This read-only check returns approve, deny, or human_review "
            "with the reason and, when available, the next eligible date."
        ),
    )(requests.check_request_eligibility)
    mcp.tool(
        title="Open a human review case",
        description=(
            "Use for a direct referral when a person needs to review a request. "
            "Supply the employee ID, the employee's original wording, and the "
            "specific reason for review. Each call creates a case and returns its "
            "review ID, even for an unknown employee. If submit_request already "
            "returned a review ID, use that existing case."
        ),
    )(requests.flag_for_human_review)
    mcp.tool(
        title="Submit an equipment request",
        description=(
            "Call once to file a request for one item. Supply the employee ID, item, "
            "original request text, and intent. The default intent is routine. Each "
            "call saves a new submission and returns its ID and policy decision. If "
            "review is required, the receipt also includes the ID of the case opened "
            "by this call."
        ),
    )(requests.submit_request)
    return mcp


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run the equipment MCP server over Streamable HTTP."
    )
    parser.add_argument("--database", type=Path, default=Path("equipment.sqlite3"))
    parser.add_argument("--port", type=int, default=43817)
    args = parser.parse_args()
    configure("equipment-server")
    initialize(args.database)
    requests = EquipmentRequests(args.database)
    create_server(requests, args.port).run(transport="streamable-http")


if __name__ == "__main__":
    main()
