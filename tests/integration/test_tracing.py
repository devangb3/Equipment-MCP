"""Check the MCP trace boundary with an actual client and application server."""

import json
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

import equipment_telemetry
from agent.client import execute_tool
from server.__main__ import create_server
from server.database import initialize
from server.services import EquipmentRequests


@pytest.mark.anyio
@pytest.mark.parametrize("anyio_backend", ["asyncio"])
async def test_tool_trace_crosses_mcp_with_employee_input_and_output(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    database = tmp_path / "equipment.sqlite3"
    initialize(database)
    server = create_server(EquipmentRequests(database))
    exporter = InMemorySpanExporter()
    provider = TracerProvider(shutdown_on_exit=False)
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(equipment_telemetry, "tracer", provider.get_tracer("test"))

    async with create_connected_server_and_client_session(server) as session:
        with equipment_telemetry.operation("equipment.request", "AGENT"):
            employee = await execute_tool(session, "get_employee_info", {"employee_id": "S1"})

    execution, call, request = exporter.get_finished_spans()
    assert (
        execution.name,
        execution.parent and execution.parent.span_id,
        call.parent,
        execution.context.trace_id == request.context.trace_id,
        [
            (json.loads(str((span.attributes or {})["input.value"])),
             json.loads(str((span.attributes or {})["output.value"])))
            for span in (execution, call)
        ],
    ) == (
        "mcp.execute",
        call.context.span_id,
        request.context,
        True,
        [({"employee_id": "S1"}, employee)] * 2,
    )
