"""DB ops for the fork-owned LLM usage tracking feature.

Phase 1 of the LLM usage dashboard. See
``fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md``.

Per ``AGENTS.md``: all DB writes for this feature live here. The Postgres
table ``llm_usage_event`` is created by the migration
``backend/alembic/versions/a1b2c3d4e5f6_add_llm_usage_event.py``.

This module deliberately uses raw SQLAlchemy Core (``sa.Table`` +
``insert``/``select``) rather than declaring a SQLAlchemy ORM model on
``onyx.db.models.Base``. Reasons:

1. The table is fork-owned. Adding it to ``onyx/db/models.py`` would be
   an upstream patch on every column we add, which we want to avoid per
   fork governance.
2. Alembic's autogenerate is not used in this repo (migrations are hand
   written per ``AGENTS.md``), so we lose nothing by not registering
   with ``Base.metadata``.
3. The processor needs to insert from background contexts where having
   a lightweight Core insert is simpler than session-state ORM bookkeeping.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from onyx.utils.logger import setup_logger

logger = setup_logger()


# ---------------------------------------------------------------------------
# Table definition (matches the alembic migration). Keep columns in sync.
# ---------------------------------------------------------------------------

_metadata = sa.MetaData()

llm_usage_event_table = sa.Table(
    "llm_usage_event",
    _metadata,
    sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
    sa.Column(
        "created_at",
        sa.DateTime(timezone=True),
        server_default=sa.text("now()"),
        nullable=False,
    ),
    sa.Column("tenant_id", sa.String(), nullable=False),
    sa.Column("user_id", sa.UUID(as_uuid=True), nullable=True),
    sa.Column("chat_session_id", sa.UUID(as_uuid=True), nullable=True),
    sa.Column("flow", sa.String(), nullable=False),
    sa.Column("model", sa.String(), nullable=False),
    sa.Column("provider", sa.String(), nullable=True),
    sa.Column("trace_id", sa.String(), nullable=True),
    sa.Column("span_id", sa.String(), nullable=True),
    sa.Column("input_tokens", sa.Integer(), nullable=False),
    sa.Column("output_tokens", sa.Integer(), nullable=False),
    sa.Column("cache_read_input_tokens", sa.Integer(), nullable=True),
    sa.Column("cache_creation_input_tokens", sa.Integer(), nullable=True),
    sa.Column("cost_cents", sa.Numeric(12, 6), nullable=False),
    sa.Column("event_kind", sa.String(), nullable=False),
    sa.Column("pricing_rule_id", sa.BigInteger(), nullable=True),
    sa.Column("billed_cost_cents", sa.Numeric(12, 6), nullable=True),
    sa.Column("tier_id", sa.BigInteger(), nullable=True),
    sa.Column("budget_id", sa.BigInteger(), nullable=True),
)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class LLMUsageEventInput:
    """Phase-1 fields written by ``OnyxUsageMeterProcessor``."""

    tenant_id: str
    flow: str
    model: str
    provider: str | None
    input_tokens: int
    output_tokens: int
    cost_cents: float
    chat_session_id: UUID | None = None
    user_id: UUID | None = None
    trace_id: str | None = None
    span_id: str | None = None
    cache_read_input_tokens: int | None = None
    cache_creation_input_tokens: int | None = None
    event_kind: str = "llm"


def record_llm_usage_event(
    db_session: Session,
    event: LLMUsageEventInput,
) -> None:
    """Insert one row. Caller owns session and commit semantics.

    Raises whatever SQLAlchemy raises. The processor wraps this call in a
    broad ``except Exception`` and logs — tracing must never raise.
    """
    db_session.execute(
        sa.insert(llm_usage_event_table).values(
            tenant_id=event.tenant_id,
            user_id=event.user_id,
            chat_session_id=event.chat_session_id,
            flow=event.flow,
            model=event.model,
            provider=event.provider,
            trace_id=event.trace_id,
            span_id=event.span_id,
            input_tokens=event.input_tokens,
            output_tokens=event.output_tokens,
            cache_read_input_tokens=event.cache_read_input_tokens,
            cache_creation_input_tokens=event.cache_creation_input_tokens,
            cost_cents=Decimal(str(event.cost_cents)),
            event_kind=event.event_kind,
        )
    )


def resolve_user_id_from_chat_session(
    db_session: Session,
    chat_session_id: UUID,
) -> UUID | None:
    """Look up ``chat_session.user_id``. Returns None if the session is
    anonymous or not found."""
    row = db_session.execute(
        sa.text("SELECT user_id FROM chat_session WHERE id = :sid LIMIT 1"),
        {"sid": str(chat_session_id)},
    ).first()
    if row is None:
        return None
    raw = row[0]
    if raw is None:
        return None
    if isinstance(raw, UUID):
        return raw
    return UUID(str(raw))


# ---------------------------------------------------------------------------
# Read API (powers /admin/llm-usage/summary)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class UserUsageRow:
    """One row of the per-user summary.

    ``user_id``/``email`` are None for the System bucket — events that
    have no chat session (background workers: indexing, KG extraction,
    embed_passage, etc.).
    """

    user_id: UUID | None
    email: str | None
    total_input_tokens: int
    total_output_tokens: int
    total_cost_cents: float
    call_count: int


def summarize_usage_by_user(
    db_session: Session,
    tenant_id: str,
    start: datetime,
    end: datetime,
) -> list[UserUsageRow]:
    """Aggregate ``llm_usage_event`` for one tenant over [start, end).

    Rows with ``user_id IS NULL`` collapse into a single System bucket.
    """
    sql = sa.text(
        """
        SELECT
            e.user_id                        AS user_id,
            u.email                          AS email,
            COALESCE(SUM(e.input_tokens), 0) AS total_input_tokens,
            COALESCE(SUM(e.output_tokens), 0) AS total_output_tokens,
            COALESCE(SUM(e.cost_cents), 0)   AS total_cost_cents,
            COUNT(*)                         AS call_count
        FROM llm_usage_event e
        LEFT JOIN "user" u ON u.id = e.user_id
        WHERE e.tenant_id = :tenant_id
          AND e.created_at >= :start
          AND e.created_at <  :end
        GROUP BY e.user_id, u.email
        ORDER BY total_cost_cents DESC NULLS LAST
        """
    )
    result = db_session.execute(
        sql,
        {
            "tenant_id": tenant_id,
            "start": start,
            "end": end,
        },
    )
    rows: list[UserUsageRow] = []
    for r in result:
        raw_user_id = r.user_id
        user_id_val: UUID | None
        if raw_user_id is None:
            user_id_val = None
        elif isinstance(raw_user_id, UUID):
            user_id_val = raw_user_id
        else:
            user_id_val = UUID(str(raw_user_id))
        rows.append(
            UserUsageRow(
                user_id=user_id_val,
                email=r.email,
                total_input_tokens=int(r.total_input_tokens or 0),
                total_output_tokens=int(r.total_output_tokens or 0),
                total_cost_cents=float(r.total_cost_cents or 0),
                call_count=int(r.call_count or 0),
            )
        )
    return rows
