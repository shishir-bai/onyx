"""Fork-owned ``TracingProcessor`` that persists every ``GenerationSpanData``
to the ``llm_usage_event`` table.

Phase 1 of the LLM usage dashboard. See
``fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md``.

Design notes:

- Mirrors the Langfuse processor's ``on_trace_start``/``on_trace_end``
  pattern: trace metadata (``tenant_id``, ``chat_session_id``) is cached
  keyed by ``trace_id`` and read back inside ``on_span_end``. This avoids
  patching every ``with trace(...):`` site to also push ``user_id``.
- ``user_id`` is resolved at write time by joining ``chat_session.user_id``
  on the cached ``chat_session_id``. Background-worker spans (no chat
  session in metadata) land with ``user_id = NULL`` and surface in the
  dashboard as a "System" bucket — exactly the behavior we want for
  internal-expense visibility.
- Tracing must never raise. Every code path is wrapped in
  ``try/except Exception`` and only logs.
- Inline writes per ``on_span_end``. Matches Braintrust/Langfuse precedent
  and avoids introducing a buffer thread that would survive worker
  restarts uncleanly.
"""

from __future__ import annotations

import threading
from typing import Any
from uuid import UUID

from onyx.db.engine.sql_engine import get_session_with_tenant
from onyx.db.llm_usage import LLMUsageEventInput
from onyx.db.llm_usage import record_llm_usage_event
from onyx.db.llm_usage import resolve_user_id_from_chat_session
from onyx.llm.cost import calculate_llm_cost_cents
from onyx.tracing.framework.processor_interface import TracingProcessor
from onyx.tracing.framework.span_data import GenerationSpanData
from onyx.tracing.framework.span_data import SpanData
from onyx.tracing.framework.spans import Span
from onyx.tracing.framework.traces import Trace
from onyx.utils.logger import setup_logger

logger = setup_logger()


class OnyxUsageMeterProcessor(TracingProcessor):
    """Persists generation-span usage to the fork ``llm_usage_event`` table.

    Always-on. No env-var gate: the in-DB observability is the whole point.
    Self-hosted models for which ``calculate_llm_cost_cents`` returns 0
    still get a row written; only ``cost_cents`` is zero.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # trace_id -> metadata dict (tenant_id, chat_session_id)
        self._trace_metadata: dict[str, dict[str, Any]] = {}

    # ------------------------------------------------------------------
    # Trace lifecycle — mirror the Langfuse pattern: cache metadata by
    # trace_id on start, drop on end.
    # ------------------------------------------------------------------

    def on_trace_start(self, trace: Trace) -> None:
        try:
            exported = trace.export() or {}
            metadata = exported.get("metadata") or {}
            with self._lock:
                self._trace_metadata[trace.trace_id] = dict(metadata)
        except Exception:
            logger.exception("OnyxUsageMeterProcessor.on_trace_start failed")

    def on_trace_end(self, trace: Trace) -> None:
        try:
            with self._lock:
                self._trace_metadata.pop(trace.trace_id, None)
        except Exception:
            logger.exception("OnyxUsageMeterProcessor.on_trace_end failed")

    # ------------------------------------------------------------------
    # Span lifecycle — only ``on_span_end`` does real work, and only for
    # GenerationSpanData (everything else is non-LLM).
    # ------------------------------------------------------------------

    def on_span_start(self, span: Span[SpanData]) -> None:  # noqa: ARG002
        # No-op: we only need final usage data which is populated by the
        # caller via ``record_llm_response`` / ``record_llm_span_output``
        # before ``on_span_end`` fires.
        return

    def on_span_end(self, span: Span[SpanData]) -> None:
        try:
            data = span.span_data
            if not isinstance(data, GenerationSpanData):
                return

            with self._lock:
                metadata = dict(self._trace_metadata.get(span.trace_id) or {})

            tenant_id = metadata.get("tenant_id")
            if not tenant_id:
                # Without a tenant_id we cannot route the row in a
                # multi-tenant deploy. In single-tenant deployments
                # ``trace(...)`` always sets tenant_id = "public" via
                # ``get_current_tenant_id()``. If it's missing, drop.
                logger.debug(
                    "OnyxUsageMeterProcessor: skipping span %s — "
                    "no tenant_id in trace metadata",
                    span.span_id,
                )
                return

            chat_session_id = _coerce_uuid(metadata.get("chat_session_id"))
            event = _build_event(
                tenant_id=tenant_id,
                trace_id=span.trace_id,
                span_id=span.span_id,
                chat_session_id=chat_session_id,
                data=data,
            )
            if event is None:
                return

            with get_session_with_tenant(tenant_id=tenant_id) as session:
                if chat_session_id is not None:
                    resolved_user = resolve_user_id_from_chat_session(
                        session, chat_session_id
                    )
                    if resolved_user is not None:
                        event = _replace_user_id(event, resolved_user)
                record_llm_usage_event(session, event)
                session.commit()

        except Exception:
            # NEVER let tracing raise into the LLM call site.
            logger.exception("OnyxUsageMeterProcessor.on_span_end failed")

    # ------------------------------------------------------------------
    # Lifecycle hooks — inline writes mean nothing to flush.
    # ------------------------------------------------------------------

    def force_flush(self) -> None:
        return

    def shutdown(self) -> None:
        return


# ---------------------------------------------------------------------------
# Helpers (private — kept module-level to keep the class focused)
# ---------------------------------------------------------------------------


def _coerce_uuid(value: Any) -> UUID | None:
    if value is None:
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (ValueError, AttributeError, TypeError):
        return None


def _build_event(
    tenant_id: str,
    trace_id: str,
    span_id: str,
    chat_session_id: UUID | None,
    data: GenerationSpanData,
) -> LLMUsageEventInput | None:
    """Assemble an ``LLMUsageEventInput`` from a generation span. Returns
    None if the span lacks the minimum information to be useful (no model)."""
    model = data.model or ""
    if not model:
        return None

    model_config = data.model_config or {}
    flow = (
        model_config.get("flow") if isinstance(model_config, dict) else None
    ) or "untagged"
    provider = (
        model_config.get("model_provider") if isinstance(model_config, dict) else None
    )

    usage = data.usage or {}
    input_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    output_tokens = int(
        usage.get("completion_tokens") or usage.get("output_tokens") or 0
    )
    cache_read = usage.get("cache_read_input_tokens")
    cache_create = usage.get("cache_creation_input_tokens")

    # Compute cost. Returns 0.0 for unknown / self-hosted models — which is
    # fine: the event is still recorded, with cost_cents = 0, and Phase 2's
    # pricing override can replace it later.
    cost_cents = calculate_llm_cost_cents(
        model_name=model,
        prompt_tokens=input_tokens,
        completion_tokens=output_tokens,
    )

    return LLMUsageEventInput(
        tenant_id=tenant_id,
        chat_session_id=chat_session_id,
        flow=str(flow),
        model=model,
        provider=str(provider) if provider else None,
        trace_id=trace_id,
        span_id=span_id,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_input_tokens=int(cache_read) if cache_read is not None else None,
        cache_creation_input_tokens=(
            int(cache_create) if cache_create is not None else None
        ),
        cost_cents=float(cost_cents),
    )


def _replace_user_id(event: LLMUsageEventInput, user_id: UUID) -> LLMUsageEventInput:
    """Return a copy of ``event`` with ``user_id`` set."""
    return LLMUsageEventInput(
        tenant_id=event.tenant_id,
        flow=event.flow,
        model=event.model,
        provider=event.provider,
        input_tokens=event.input_tokens,
        output_tokens=event.output_tokens,
        cost_cents=event.cost_cents,
        chat_session_id=event.chat_session_id,
        user_id=user_id,
        trace_id=event.trace_id,
        span_id=event.span_id,
        cache_read_input_tokens=event.cache_read_input_tokens,
        cache_creation_input_tokens=event.cache_creation_input_tokens,
        event_kind=event.event_kind,
    )
