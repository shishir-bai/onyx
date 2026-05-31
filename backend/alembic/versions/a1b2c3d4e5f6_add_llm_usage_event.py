"""Add llm_usage_event table for fork LLM usage tracking.

Fork-owned migration. Phase 1 of the LLM usage dashboard
(see fork/dev/plans/2026-05-31_llm-usage-tracking-phase1.md).

The table is forward-compatible with Phase 2 (pricing overrides, tiers,
budgets): the nullable columns ``pricing_rule_id``, ``billed_cost_cents``,
``tier_id``, ``budget_id`` are reserved here so Phase 2 only adds new
tables and does not ALTER this one. ``event_kind`` is a discriminator
that lets non-LLM events (tool calls, compute) share the table later
without a schema change.

Revision ID: a1b2c3d4e5f6
Revises: ea418a384b9d
Create Date: 2026-05-31 00:00:00.000000

"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "a1b2c3d4e5f6"
down_revision = "ea418a384b9d"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "llm_usage_event",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("tenant_id", sa.String(), nullable=False),
        sa.Column("user_id", sa.UUID(as_uuid=True), nullable=True),
        sa.Column("chat_session_id", sa.UUID(as_uuid=True), nullable=True),
        # Generation context
        sa.Column("flow", sa.String(), nullable=False),
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=True),
        # Tracing identifiers (useful for correlating with Braintrust/Langfuse)
        sa.Column("trace_id", sa.String(), nullable=True),
        sa.Column("span_id", sa.String(), nullable=True),
        # Token usage
        sa.Column(
            "input_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "output_tokens",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column("cache_read_input_tokens", sa.Integer(), nullable=True),
        sa.Column("cache_creation_input_tokens", sa.Integer(), nullable=True),
        # Cost (in cents). NUMERIC(12,6) lets us record sub-cent values
        # accurately for cheap calls (e.g. embed_query).
        sa.Column(
            "cost_cents",
            sa.Numeric(12, 6),
            nullable=False,
            server_default=sa.text("0"),
        ),
        # Discriminator for future event kinds (tool, compute). Phase 1
        # only writes 'llm'.
        sa.Column(
            "event_kind",
            sa.String(),
            nullable=False,
            server_default=sa.text("'llm'"),
        ),
        # Forward-compat columns (populated by Phase 2). No FKs here —
        # the referenced tables don't exist yet. Phase 2's migration
        # will add the FK constraints.
        sa.Column("pricing_rule_id", sa.BigInteger(), nullable=True),
        sa.Column("billed_cost_cents", sa.Numeric(12, 6), nullable=True),
        sa.Column("tier_id", sa.BigInteger(), nullable=True),
        sa.Column("budget_id", sa.BigInteger(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            ondelete="SET NULL",
        ),
    )

    op.create_index(
        "ix_llm_usage_event_tenant_created",
        "llm_usage_event",
        ["tenant_id", "created_at"],
    )
    op.create_index(
        "ix_llm_usage_event_tenant_user_created",
        "llm_usage_event",
        ["tenant_id", "user_id", "created_at"],
    )
    op.create_index(
        "ix_llm_usage_event_tenant_flow_created",
        "llm_usage_event",
        ["tenant_id", "flow", "created_at"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_llm_usage_event_tenant_flow_created",
        table_name="llm_usage_event",
    )
    op.drop_index(
        "ix_llm_usage_event_tenant_user_created",
        table_name="llm_usage_event",
    )
    op.drop_index(
        "ix_llm_usage_event_tenant_created",
        table_name="llm_usage_event",
    )
    op.drop_table("llm_usage_event")
