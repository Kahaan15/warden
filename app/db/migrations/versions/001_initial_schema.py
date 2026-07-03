"""Initial schema — all seven tables from §13.2.

Revision ID: 001
Revises: None
Create Date: 2026-07-03
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # ── incidents ────────────────────────────────────────────
    op.create_table(
        "incidents",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column("goal", sa.Text, nullable=False),
        sa.Column("context_json", sa.Text, nullable=True),
        sa.Column("state", sa.Text, nullable=False),
        sa.Column("created_at", sa.Text, nullable=False),
        sa.Column("updated_at", sa.Text, nullable=False),
        sa.Column("resolved_at", sa.Text, nullable=True),
    )

    # ── state_transitions (APPEND-ONLY) ─────────────────────
    op.create_table(
        "state_transitions",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "incident_id", sa.Text, sa.ForeignKey("incidents.id"), nullable=False
        ),
        sa.Column("from_state", sa.Text, nullable=True),
        sa.Column("to_state", sa.Text, nullable=False),
        sa.Column("reason", sa.Text, nullable=True),
        sa.Column("transitioned_at", sa.Text, nullable=False),
    )

    # ── hypotheses ───────────────────────────────────────────
    op.create_table(
        "hypotheses",
        sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
        sa.Column(
            "incident_id", sa.Text, sa.ForeignKey("incidents.id"), nullable=False
        ),
        sa.Column("summary", sa.Text, nullable=False),
        sa.Column("confidence", sa.Float, nullable=False),
        sa.Column("supporting_evidence_json", sa.Text, nullable=True),
        sa.Column("contradicting_evidence_json", sa.Text, nullable=True),
        sa.Column("created_at", sa.Text, nullable=False),
    )

    # ── tool_calls (APPEND-ONLY audit log) ───────────────────
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Text, primary_key=True),
        sa.Column(
            "incident_id", sa.Text, sa.ForeignKey("incidents.id"), nullable=False
        ),
        sa.Column("tool_name", sa.Text, nullable=False),
        sa.Column("kind", sa.Text, nullable=False),  # "read" | "write"
        sa.Column("params_json", sa.Text, nullable=False),
        sa.Column("result_json", sa.Text, nullable=True),
        sa.Column("success", sa.Integer, nullable=False),  # 0 | 1
        sa.Column("approval_token", sa.Text, nullable=True),
        sa.Column("started_at", sa.Text, nullable=False),
        sa.Column("duration_ms", sa.Integer, nullable=True),
    )

    # ── approvals ────────────────────────────────────────────
    op.create_table(
        "approvals",
        sa.Column("token", sa.Text, primary_key=True),
        sa.Column(
            "incident_id", sa.Text, sa.ForeignKey("incidents.id"), nullable=False
        ),
        sa.Column("tool_name", sa.Text, nullable=False),
        sa.Column("params_hash", sa.Text, nullable=False),
        sa.Column("decision", sa.Text, nullable=True),
        sa.Column("issued_at", sa.Text, nullable=False),
        sa.Column("expires_at", sa.Text, nullable=False),
        sa.Column("decided_at", sa.Text, nullable=True),
    )

    # ── reports ──────────────────────────────────────────────
    op.create_table(
        "reports",
        sa.Column(
            "incident_id",
            sa.Text,
            sa.ForeignKey("incidents.id"),
            primary_key=True,
        ),
        sa.Column("markdown", sa.Text, nullable=False),
        sa.Column("json_summary", sa.Text, nullable=False),
        sa.Column("generated_at", sa.Text, nullable=False),
    )

    # ── incident_memory ──────────────────────────────────────
    op.create_table(
        "incident_memory",
        sa.Column(
            "incident_id",
            sa.Text,
            sa.ForeignKey("incidents.id"),
            primary_key=True,
        ),
        sa.Column("embedding", sa.LargeBinary, nullable=False),
        sa.Column("embedding_model", sa.Text, nullable=False),
        sa.Column("summary", sa.Text, nullable=False),
    )


def downgrade() -> None:
    op.drop_table("incident_memory")
    op.drop_table("reports")
    op.drop_table("approvals")
    op.drop_table("tool_calls")
    op.drop_table("hypotheses")
    op.drop_table("state_transitions")
    op.drop_table("incidents")
