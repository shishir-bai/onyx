"""Admin-only read API for the LLM usage dashboard.

Phase 1 of the LLM usage dashboard. See
``fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md``.

Phase 1 exposes a single endpoint:

    GET /admin/llm-usage/summary?start=<iso>&end=<iso>

Returns totals grouped by user. Background-worker rows (``user_id IS NULL``)
collapse into a single ``System`` bucket.
"""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from pydantic import BaseModel
from sqlalchemy.orm import Session

from onyx.auth.permissions import require_permission
from onyx.db.engine.sql_engine import get_session
from onyx.db.enums import Permission
from onyx.db.llm_usage import summarize_usage_by_user
from onyx.db.models import User
from onyx.error_handling.error_codes import OnyxErrorCode
from onyx.error_handling.exceptions import OnyxError
from onyx.utils.logger import setup_logger
from shared_configs.contextvars import get_current_tenant_id

logger = setup_logger()

admin_router = APIRouter(prefix="/admin/llm-usage")


# Cap on how wide a window we'll aggregate in a single call. Keeps the
# aggregation predictable on a non-partitioned table. Phase 2 may relax
# this once we add a materialized rollup table.
_MAX_RANGE_DAYS = 90


class UserUsageSummary(BaseModel):
    """One row in the per-user summary response.

    ``user_id`` and ``email`` are null for the System bucket — events with
    no chat session (background workers, indexing, KG extraction, etc.).
    """

    user_id: UUID | None
    email: str | None
    total_input_tokens: int
    total_output_tokens: int
    total_cost_cents: float
    call_count: int


@admin_router.get("/summary")
def get_usage_summary(
    start: datetime | None = Query(default=None),
    end: datetime | None = Query(default=None),
    _: User = Depends(require_permission(Permission.FULL_ADMIN_PANEL_ACCESS)),
    db_session: Session = Depends(get_session),
) -> list[UserUsageSummary]:
    """Return LLM usage totals grouped by user for the current tenant.

    Defaults to the last 7 days when no range is supplied.
    """
    end_dt = _normalize_to_utc(end) or datetime.now(timezone.utc)
    start_dt = _normalize_to_utc(start) or (end_dt - timedelta(days=7))

    if start_dt >= end_dt:
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            "start must be earlier than end",
        )
    if (end_dt - start_dt) > timedelta(days=_MAX_RANGE_DAYS):
        raise OnyxError(
            OnyxErrorCode.INVALID_INPUT,
            f"date range cannot exceed {_MAX_RANGE_DAYS} days",
        )

    tenant_id = get_current_tenant_id()
    rows = summarize_usage_by_user(
        db_session=db_session,
        tenant_id=tenant_id,
        start=start_dt,
        end=end_dt,
    )
    return [
        UserUsageSummary(
            user_id=row.user_id,
            email=row.email,
            total_input_tokens=row.total_input_tokens,
            total_output_tokens=row.total_output_tokens,
            total_cost_cents=row.total_cost_cents,
            call_count=row.call_count,
        )
        for row in rows
    ]


def _normalize_to_utc(value: datetime | None) -> datetime | None:
    """Treat naive datetimes as UTC; preserve aware ones as-is."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
