"""contract tracked fields + shared change log

Revision ID: 0001_contract_change_log
Revises:
Create Date: 2026-12-13 23:20:00.000000

Creates:
  * crm_contract       -- contract master data with the 15 tracked fields
  * crm_change_log     -- shared enterprise change history rows for contracts
                          (same table the other CRM objects write to)
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0001_contract_change_log"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crm_change_log",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("object_type", sa.String(length=64), nullable=False),
        sa.Column("object_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("actor_type", sa.String(length=16), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=False),
        sa.Column("changes", sa.JSON(), nullable=False),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("operation_id", sa.String(length=200), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id",
            "object_type",
            "object_id",
            "operation_id",
            name="uq_crm_change_log_operation",
        ),
    )
    op.create_index(
        "ix_crm_change_log_object_seq",
        "crm_change_log",
        ["object_type", "object_id", "seq"],
    )
    op.create_index(
        "ix_crm_change_log_org_created",
        "crm_change_log",
        ["org_id", "created_at"],
    )

    op.create_table(
        "crm_contract",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("site_id", sa.Uuid(), nullable=True),
        sa.Column("contract_no", sa.String(length=64), nullable=False),
        sa.Column("amount_fen", sa.BigInteger(), nullable=False),
        sa.Column("party_a_name", sa.String(length=200), nullable=True),
        sa.Column("party_a_uscc", sa.String(length=32), nullable=True),
        sa.Column("party_b_name", sa.String(length=200), nullable=True),
        sa.Column("party_b_uscc", sa.String(length=32), nullable=True),
        sa.Column("sign_date", sa.Date(), nullable=True),
        sa.Column("start_date", sa.Date(), nullable=True),
        sa.Column("end_date", sa.Date(), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("esign_status", sa.String(length=32), nullable=False),
        sa.Column("esign_flow_id", sa.String(length=128), nullable=True),
        sa.Column("esign_last_seq", sa.BigInteger(), nullable=True),
        sa.Column("file_key", sa.String(length=512), nullable=True),
        sa.Column("terminated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("terminate_reason", sa.String(length=500), nullable=True),
        sa.Column("log_seq", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "org_id", "contract_no", name="uq_crm_contract_org_contract_no"
        ),
    )
    op.create_index("ix_crm_contract_org_id", "crm_contract", ["org_id"])
    op.create_index(
        "ix_crm_contract_org_status", "crm_contract", ["org_id", "status"]
    )


def downgrade() -> None:
    op.drop_index("ix_crm_contract_org_status", table_name="crm_contract")
    op.drop_index("ix_crm_contract_org_id", table_name="crm_contract")
    op.drop_table("crm_contract")

    op.drop_index("ix_crm_change_log_org_created", table_name="crm_change_log")
    op.drop_index("ix_crm_change_log_object_seq", table_name="crm_change_log")
    op.drop_table("crm_change_log")
