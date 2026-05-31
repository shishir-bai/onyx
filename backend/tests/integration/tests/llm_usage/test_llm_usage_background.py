"""Integration test for background-worker LLM usage capture.

Phase 1 of the LLM usage dashboard. See
``fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md``.

This test specifically verifies patch P-006: that LLM/embedding calls made
inside the docprocessing celery worker (which establishes no trace of its
own) are still recorded as ``llm_usage_event`` rows. Without P-006's
``ensure_trace`` wrap in ``run_indexing_pipeline``, these spans would be
NoOp and silently dropped — defeating the internal-expense tracking goal.

The robust signal is the ``embed_passage`` flow: it fires on every indexing
pass regardless of whether contextual RAG is configured, and it crosses the
model_server boundary via ``traced_llm_call``. If P-006 works, an indexing
pass produces ≥1 ``embed_passage`` row with ``user_id IS NULL`` (no chat
session → System bucket) and a populated ``tenant_id``.
"""

from __future__ import annotations

import uuid

import httpx
import sqlalchemy as sa

from onyx.configs.constants import DocumentSource
from onyx.connectors.mock_connector.connector import MockConnectorCheckpoint
from onyx.connectors.models import InputType
from onyx.db.engine.sql_engine import get_session_with_current_tenant
from tests.integration.common_utils.constants import MOCK_CONNECTOR_SERVER_HOST
from tests.integration.common_utils.constants import MOCK_CONNECTOR_SERVER_PORT
from tests.integration.common_utils.managers.cc_pair import CCPairManager
from tests.integration.common_utils.managers.index_attempt import IndexAttemptManager
from tests.integration.common_utils.test_document_utils import create_test_document
from tests.integration.common_utils.test_models import DATestUser


def _count_background_events() -> int:
    """Count usage rows that have no chat session — i.e. background / system
    work. embed_passage during indexing is the canonical example."""
    with get_session_with_current_tenant() as db_session:
        return int(
            db_session.execute(
                sa.text(
                    """
                    SELECT COUNT(*)
                    FROM llm_usage_event
                    WHERE chat_session_id IS NULL
                      AND user_id IS NULL
                      AND flow = 'embed_passage'
                    """
                )
            ).scalar()
            or 0
        )


def test_background_indexing_records_usage(
    mock_server_client: httpx.Client,
    admin_user: DATestUser,
) -> None:
    """An indexing pass through the docprocessing worker produces
    ``embed_passage`` usage rows tagged as system (no user, no session).

    This is the regression guard for P-006."""
    before = _count_background_events()

    test_doc = create_test_document(doc_id=f"usage-bg-{uuid.uuid4()}")
    response = mock_server_client.post(
        "/set-behavior",
        json=[
            {
                "documents": [test_doc.model_dump(mode="json")],
                "checkpoint": MockConnectorCheckpoint(has_more=False).model_dump(
                    mode="json"
                ),
                "failures": [],
            }
        ],
    )
    assert response.status_code == 200

    cc_pair = CCPairManager.create_from_scratch(
        name=f"usage-bg-{uuid.uuid4()}",
        source=DocumentSource.MOCK_CONNECTOR,
        input_type=InputType.POLL,
        connector_specific_config={
            "mock_server_host": MOCK_CONNECTOR_SERVER_HOST,
            "mock_server_port": MOCK_CONNECTOR_SERVER_PORT,
        },
        user_performing_action=admin_user,
    )

    index_attempt = IndexAttemptManager.wait_for_index_attempt_start(
        cc_pair_id=cc_pair.id,
        user_performing_action=admin_user,
    )
    IndexAttemptManager.wait_for_index_attempt_completion(
        index_attempt_id=index_attempt.id,
        cc_pair_id=cc_pair.id,
        user_performing_action=admin_user,
    )

    after = _count_background_events()
    assert after > before, (
        "Expected ≥1 new background embed_passage llm_usage_event row after an "
        "indexing pass. If this is 0, P-006 (ensure_trace in "
        "run_indexing_pipeline) is missing or broken — background-worker LLM "
        "spans are being dropped as NoOp."
    )
