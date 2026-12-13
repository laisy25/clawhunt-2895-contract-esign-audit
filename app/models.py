"""SQLAlchemy 2 models.

Business-table conventions: id(UUID), org_id, site_id, created_at, created_by,
updated_at, deleted_at (soft delete). Money is stored as integer cents
(``amount_fen``). Portable between PostgreSQL 16 and SQLite so the same Alembic
migration runs in CI and locally.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Date,
    DateTime,
    Index,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class Contract(Base):
    __tablename__ = "crm_contract"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    site_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)

    contract_no: Mapped[str] = mapped_column(String(64), nullable=False)
    # money in cents (integer), never float
    amount_fen: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)

    party_a_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    party_a_uscc: Mapped[str | None] = mapped_column(String(32), nullable=True)
    party_b_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    party_b_uscc: Mapped[str | None] = mapped_column(String(32), nullable=True)

    sign_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)

    status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    esign_status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="none"
    )
    esign_flow_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # highest external event sequence already applied (out-of-order detection)
    esign_last_seq: Mapped[int | None] = mapped_column(BigInteger, nullable=True)

    file_key: Mapped[str | None] = mapped_column(String(512), nullable=True)

    terminated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    terminate_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)

    # per-object monotonic counter, the ordering key of its change trail
    log_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    __table_args__ = (
        UniqueConstraint(
            "org_id", "contract_no", name="uq_crm_contract_org_contract_no"
        ),
        Index("ix_crm_contract_org_id", "org_id"),
        Index("ix_crm_contract_org_status", "org_id", "status"),
    )


class CrmChangeLog(Base):
    """Shared enterprise change history (same table the CRM objects write to).

    ``operation_id`` is the dedupe key of one external operation/event; the
    unique constraint makes re-delivery a no-op instead of a duplicate trail.
    """

    __tablename__ = "crm_change_log"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    org_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)
    object_type: Mapped[str] = mapped_column(String(64), nullable=False)
    object_id: Mapped[uuid.UUID] = mapped_column(Uuid, nullable=False)

    # create | update | terminate | event
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    # user | service | system
    actor_type: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False)

    before: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    after: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    changes: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    operation_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # monotonic per-object ordering key (1, 2, 3 ...)
    seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "org_id",
            "object_type",
            "object_id",
            "operation_id",
            name="uq_crm_change_log_operation",
        ),
        Index("ix_crm_change_log_object_seq", "object_type", "object_id", "seq"),
        Index("ix_crm_change_log_org_created", "org_id", "created_at"),
    )
