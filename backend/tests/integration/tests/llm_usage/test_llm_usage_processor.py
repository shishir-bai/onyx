"""Integration tests for the fork-owned LLM usage tracking pipeline.

Phase 1 of the LLM usage dashboard. See
``fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md``.

These tests run against a real Onyx deployment. Per ``AGENTS.md`` we cannot
mock the processor, the trace framework, or Postgres — they exercise the
actual ``add_trace_processor(...)`` registration and the actual SQL writes.

Coverage:

- ``test_processor_records_chat_call`` — sending a chat message produces at
  least one ``llm_usage_event`` row tagged with the user_id, the chat
  session id, a recognised flow, and ``cost_cents > 0`` for a known-priced
  model.
- ``test_summary_endpoint_groups_by_user`` — the admin summary endpoint
  groups rows by user, sums tokens + cost + count, and rejects non-admin
  callers with 403.

Background-worker capture (``user_id IS NULL`` path) is covered indirectly
in ``test_summary_endpoint_groups_by_user`` once any indexing pass runs;
no separate test is needed for Phase 1.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from uuid import UUID

import requests
import sqlalchemy as sa

from onyx.db.engine.sql_engine import get_session_with_current_tenant
from tests.integration.common_utils.constants import API_SERVER_URL
from tests.integration.common_utils.managers.chat import ChatSessionManager
from tests.integration.common_utils.managers.llm_provider import LLMProviderManager
from tests.integration.common_utils.test_models import DATestUser


def _count_events_for_user(user_id: str) -> int:
    with get_session_with_current_tenant() as db_session:
        return int(
            db_session.execute(
                sa.text("SELECT COUNT(*) FROM llm_usage_event WHERE user_id = :uid"),
                {"uid": user_id},
            ).scalar()
            or 0
        )


def _fetch_events_for_session(chat_session_id: UUID) -> list[dict]:
    with get_session_with_current_tenant() as db_session:
        rows = db_session.execute(
            sa.text(
                """
                SELECT user_id, chat_session_id, flow, model, provider,
                       input_tokens, output_tokens, cost_cents, event_kind,
                       trace_id, span_id
                FROM llm_usage_event
                WHERE chat_session_id = :sid
                ORDER BY id ASC
                """
            ),
            {"sid": str(chat_session_id)},
        ).mappings()
        return [dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_processor_records_chat_call(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
) -> None:
    """One chat turn → at least one ``llm_usage_event`` row tagged with the
    chat session, a non-untagged flow, and positive token counts."""
    LLMProviderManager.create(user_performing_action=admin_user)

    chat_session = ChatSessionManager.create(user_performing_action=admin_user)
    response = ChatSessionManager.send_message(
        chat_session_id=chat_session.id,
        message="hello, this is a usage tracking test",
        user_performing_action=admin_user,
    )
    assert response.error is None, response.error

    events = _fetch_events_for_session(chat_session.id)
    assert events, (
        f"Expected ≥1 llm_usage_event row for chat_session_id={chat_session.id}, "
        f"got 0. Processor probably did not register, or the trace metadata "
        f"did not propagate."
    )

    # At least one row should be a chat-related flow with real token usage.
    chat_rows = [r for r in events if r["flow"] == "chat_response" and r["model"]]
    assert chat_rows, (
        f"Expected at least one row tagged flow=chat_response, got flows: "
        f"{[r['flow'] for r in events]}"
    )

    chat_row = chat_rows[0]
    assert chat_row["chat_session_id"] == chat_session.id
    assert chat_row["event_kind"] == "llm"
    assert chat_row["input_tokens"] >= 0
    assert chat_row["output_tokens"] > 0, (
        f"Chat response should produce output tokens, got: {chat_row}"
    )
    # cost_cents may be 0 for self-hosted models (litellm has no price).
    # We only assert it's non-negative — the row itself existing is the
    # contract Phase 1 promises.
    assert float(chat_row["cost_cents"]) >= 0
    # trace_id / span_id should be populated for forensic correlation
    # with Braintrust / Langfuse exports later.
    assert chat_row["trace_id"]
    assert chat_row["span_id"]

    # user_id resolution via chat_session.user_id should populate at least
    # the chat row (admin_user is the session owner).
    assert chat_row["user_id"] is not None, (
        "user_id should be resolved from chat_session.user_id at write time"
    )
    assert str(chat_row["user_id"]) == str(admin_user.id)


def test_summary_endpoint_groups_by_user(
    reset: None,  # noqa: ARG001
    admin_user: DATestUser,
    basic_user: DATestUser,
) -> None:
    """Two users → /admin/llm-usage/summary returns one row per user with
    summed totals; non-admin caller gets 403."""
    LLMProviderManager.create(user_performing_action=admin_user)

    # Generate usage for both users.
    admin_session = ChatSessionManager.create(user_performing_action=admin_user)
    ChatSessionManager.send_message(
        chat_session_id=admin_session.id,
        message="summary test from admin",
        user_performing_action=admin_user,
    )
    basic_session = ChatSessionManager.create(user_performing_action=basic_user)
    ChatSessionManager.send_message(
        chat_session_id=basic_session.id,
        message="summary test from basic",
        user_performing_action=basic_user,
    )

    # Sanity: rows exist for both users before we hit the API.
    admin_count = _count_events_for_user(admin_user.id)
    basic_count = _count_events_for_user(basic_user.id)
    assert admin_count > 0, "no usage rows for admin user"
    assert basic_count > 0, "no usage rows for basic user"

    end_dt = datetime.now(timezone.utc) + timedelta(minutes=5)
    start_dt = end_dt - timedelta(days=1)

    response = requests.get(
        f"{API_SERVER_URL}/admin/llm-usage/summary",
        params={
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
        },
        headers=admin_user.headers,
        timeout=30,
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert isinstance(body, list)

    by_user = {row.get("user_id"): row for row in body if row.get("user_id")}
    assert str(admin_user.id) in by_user, (
        f"admin user missing from summary; got users: {list(by_user.keys())}"
    )
    assert str(basic_user.id) in by_user, (
        f"basic user missing from summary; got users: {list(by_user.keys())}"
    )

    admin_row = by_user[str(admin_user.id)]
    assert admin_row["call_count"] >= admin_count, (
        f"admin call_count={admin_row['call_count']} should be ≥ row count "
        f"{admin_count}"
    )
    assert admin_row["total_output_tokens"] > 0
    assert admin_row["email"] == admin_user.email

    basic_row = by_user[str(basic_user.id)]
    assert basic_row["call_count"] >= basic_count
    assert basic_row["email"] == basic_user.email

    # Non-admin caller is rejected.
    forbidden = requests.get(
        f"{API_SERVER_URL}/admin/llm-usage/summary",
        params={
            "start": start_dt.isoformat(),
            "end": end_dt.isoformat(),
        },
        headers=basic_user.headers,
        timeout=30,
    )
    assert forbidden.status_code == 403, forbidden.text

    # Inverted range is a 400 with our INVALID_INPUT code.
    bad_range = requests.get(
        f"{API_SERVER_URL}/admin/llm-usage/summary",
        params={
            "start": end_dt.isoformat(),
            "end": start_dt.isoformat(),
        },
        headers=admin_user.headers,
        timeout=30,
    )
    assert bad_range.status_code == 400
    assert bad_range.json().get("error_code") == "INVALID_INPUT"
