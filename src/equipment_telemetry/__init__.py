"""Opt-in OpenTelemetry spans and correlated application logs."""

import json
import logging
import os
from collections.abc import Generator
from contextlib import contextmanager
from typing import Literal

from opentelemetry import trace
from opentelemetry.context import Context
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, SpanKind, StatusCode

logger = logging.getLogger("equipment")
tracer = trace.get_tracer("equipment-mcp")


class TraceFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        context = trace.get_current_span().get_span_context()
        record.trace_id = format(context.trace_id, "032x")
        record.span_id = format(context.span_id, "016x")
        return True


def configure(service: str) -> None:
    if not os.getenv("OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        return
    provider = TracerProvider(
        resource=Resource.create(
            {
                "service.name": service,
                "openinference.project.name": "equipment-mcp",
            }
        )
    )
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    handler = logging.StreamHandler()
    handler.addFilter(TraceFilter())
    handler.setFormatter(
        logging.Formatter(
            "%(levelname)s %(name)s trace_id=%(trace_id)s span_id=%(span_id)s %(message)s"
        )
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


def flush() -> None:
    provider = trace.get_tracer_provider()
    if isinstance(provider, TracerProvider):
        provider.force_flush()


def record_value(span: Span, direction: Literal["input", "output"], value: object) -> None:
    """Populate the Phoenix Input or Output panel using OpenInference attributes."""
    if not span.is_recording():
        return
    if isinstance(value, str):
        content, mime = value, "text/plain"
    else:
        content, mime = json.dumps(value, ensure_ascii=False, default=str), "application/json"
    span.set_attribute(f"{direction}.mime_type", mime)
    span.set_attribute(f"{direction}.value", content)


@contextmanager
def operation(
    name: str,
    category: str,
    *,
    attributes: dict[str, str] | None = None,
    parent: Context | None = None,
    kind: SpanKind = SpanKind.INTERNAL,
) -> Generator[Span]:
    with tracer.start_as_current_span(
        name,
        context=parent,
        kind=kind,
        attributes={"openinference.span.kind": category, **(attributes or {})},
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except BaseException as exc:
            span.set_status(StatusCode.ERROR, type(exc).__name__)
            if span.is_recording():
                logger.warning("%s failed (%s)", name, type(exc).__name__)
            raise
        else:
            if span.is_recording():
                logger.info("%s finished", name)
