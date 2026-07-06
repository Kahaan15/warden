"""SQLAlchemy ORM models — matches §13.2 schema exactly.

Seven tables: incidents, state_transitions, hypotheses, tool_calls,
approvals, reports, incident_memory.

Design constraints:
  - ``tool_calls`` and ``state_transitions`` are APPEND-ONLY in application logic.
    No UPDATE/DELETE code paths. (§13.2)
  - Timestamps are stored as ISO 8601 TEXT strings, matching the SQL schema.
    Conversion between ``datetime`` and string happens at the application boundary.
  - No SQLite-only features — schema is deliberately Postgres-portable (§13.1).
"""

from __future__ import annotations

from sqlalchemy import Float, ForeignKey, Integer, LargeBinary, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """Base class for all Warden ORM models."""


class Incident(Base):
    """An investigation triggered by a user or MCP client goal."""

    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    goal: Mapped[str] = mapped_column(Text, nullable=False)
    context_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    state: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)
    updated_at: Mapped[str] = mapped_column(Text, nullable=False)
    resolved_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class StateTransition(Base):
    """Append-only record of incident state changes (§12.3).

    APPEND-ONLY: no UPDATE or DELETE operations are permitted on this table.
    The full state history is itself part of the audit trail.
    """

    __tablename__ = "state_transitions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(
        Text, ForeignKey("incidents.id"), nullable=False
    )
    from_state: Mapped[str | None] = mapped_column(Text, nullable=True)
    to_state: Mapped[str] = mapped_column(Text, nullable=False)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    transitioned_at: Mapped[str] = mapped_column(Text, nullable=False)


class Hypothesis(Base):
    """A planner-generated hypothesis about an incident's root cause."""

    __tablename__ = "hypotheses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    incident_id: Mapped[str] = mapped_column(
        Text, ForeignKey("incidents.id"), nullable=False
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    supporting_evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    contradicting_evidence_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text, nullable=False)


class ToolCall(Base):
    """Append-only audit log of every tool invocation (§13.2).

    APPEND-ONLY: no UPDATE or DELETE operations are permitted on this table.
    Every tool invocation — read or write — gets a row here, creating an
    immutable audit trail that the Reporter (§8.4) cites in postmortems.
    """

    __tablename__ = "tool_calls"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        Text, ForeignKey("incidents.id"), nullable=False
    )
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(Text, nullable=False)  # "read" | "write"
    params_json: Mapped[str] = mapped_column(Text, nullable=False)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    success: Mapped[int] = mapped_column(Integer, nullable=False)  # 0 | 1
    approval_token: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[str] = mapped_column(Text, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Approval(Base):
    """A single-use approval token for a write tool action (§10.4).

    Tokens are scoped to the exact tool name + parameter hash they were
    issued for, so approving "restart backend-api" cannot be replayed
    to approve "restart postgres".
    """

    __tablename__ = "approvals"

    token: Mapped[str] = mapped_column(Text, primary_key=True)
    incident_id: Mapped[str] = mapped_column(
        Text, ForeignKey("incidents.id"), nullable=False
    )
    tool_name: Mapped[str] = mapped_column(Text, nullable=False)
    params_hash: Mapped[str] = mapped_column(Text, nullable=False)
    params_json: Mapped[str] = mapped_column(Text, nullable=False)
    decision: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected_outcome: Mapped[str | None] = mapped_column(Text, nullable=True)
    issued_at: Mapped[str] = mapped_column(Text, nullable=False)
    expires_at: Mapped[str] = mapped_column(Text, nullable=False)
    decided_at: Mapped[str | None] = mapped_column(Text, nullable=True)


class Report(Base):
    """Final incident postmortem — Markdown + structured JSON (§8.4)."""

    __tablename__ = "reports"

    incident_id: Mapped[str] = mapped_column(
        Text, ForeignKey("incidents.id"), primary_key=True
    )
    markdown: Mapped[str] = mapped_column(Text, nullable=False)
    json_summary: Mapped[str] = mapped_column(Text, nullable=False)
    generated_at: Mapped[str] = mapped_column(Text, nullable=False)


class IncidentMemory(Base):
    """Episodic incident memory for precedent retrieval (§11).

    Stores embeddings as serialized float32 BLOBs with cosine similarity
    computed in Python/numpy at query time — fast enough at hundreds to
    low-thousands of incidents (§11.2).
    """

    __tablename__ = "incident_memory"

    incident_id: Mapped[str] = mapped_column(
        Text, ForeignKey("incidents.id"), primary_key=True
    )
    embedding: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    embedding_model: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
