"""memory: memories and comebacks

Revision ID: f3b4c5d6e7a8
Revises: e2a3b4c5d6f7
Create Date: 2026-12-30 17:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "f3b4c5d6e7a8"
down_revision: str | Sequence[str] | None = "e2a3b4c5d6f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "memories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("scope", sa.String(length=8), nullable=False),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE")),
        sa.Column("contact_id", sa.Integer(), sa.ForeignKey("contacts.id", ondelete="CASCADE")),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("topic", sa.String(length=32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("event_date", sa.Date()),
        sa.Column("date_precision", sa.String(length=8), nullable=False),
        sa.Column("certainty", sa.String(length=16), nullable=False),
        sa.Column("can_mention", sa.Boolean(), nullable=False),
        sa.Column("source_type", sa.String(length=16), nullable=False),
        sa.Column("source_id", sa.Integer()),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("said_by", sa.String(length=320), nullable=False),
        sa.Column("said_on", sa.Date(), nullable=False),
        sa.Column("replaced_by", sa.Integer(), sa.ForeignKey("memories.id", ondelete="SET NULL")),
        sa.Column("deleted_at", sa.DateTime(timezone=True)),
        sa.Column("deleted_by", sa.String(length=64)),
    )
    op.create_index("ix_memories_company_id", "memories", ["company_id"])
    op.create_index("ix_memories_contact_id", "memories", ["contact_id"])
    op.create_table(
        "comebacks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False, unique=True),
        sa.Column(
            "company_id", sa.Integer(), sa.ForeignKey("companies.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("contact_id", sa.Integer(), sa.ForeignKey("contacts.id", ondelete="CASCADE")),
        sa.Column("memory_id", sa.Integer(), sa.ForeignKey("memories.id", ondelete="SET NULL")),
        sa.Column("trigger_id", sa.Integer(), sa.ForeignKey("triggers.id", ondelete="SET NULL")),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("on_date", sa.Date(), nullable=False),
        sa.Column("sequence_no", sa.Integer()),
        sa.Column("status", sa.String(length=16), nullable=False),
    )
    op.create_index("ix_comebacks_company_id", "comebacks", ["company_id"])


def downgrade() -> None:
    op.drop_table("comebacks")
    op.drop_table("memories")
