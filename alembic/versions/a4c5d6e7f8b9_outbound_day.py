"""outbound: leads and outbound_days

Revision ID: a4c5d6e7f8b9
Revises: b5d6e7f8a9c0
Create Date: 2026-12-30 16:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a4c5d6e7f8b9"
down_revision: str | Sequence[str] | None = "b5d6e7f8a9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _row() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.create_table(
        "leads",
        *_row(),
        sa.Column("key", sa.String(length=600), nullable=False, unique=True),
        sa.Column("company_name", sa.String(length=200), nullable=False),
        sa.Column("domain", sa.String(length=200)),
        sa.Column("city", sa.String(length=100)),
        sa.Column("first_name", sa.String(length=100)),
        sa.Column("last_name", sa.String(length=100)),
        sa.Column("title", sa.String(length=200)),
        sa.Column("email", sa.String(length=320)),
        sa.Column("email_status", sa.String(length=16)),
        sa.Column("phone", sa.String(length=40)),
        sa.Column("phone_type", sa.String(length=20)),
        sa.Column("decision", sa.String(length=32), nullable=False),
        sa.Column("bay_area_employees", sa.Integer()),
        sa.Column("work_style", sa.String(length=16)),
        sa.Column("trigger_kind", sa.String(length=64)),
        sa.Column("trigger_summary", sa.Text()),
        sa.Column("trigger_date", sa.Date()),
        sa.Column("trigger_expires", sa.Date()),
        sa.Column("trigger_score", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(length=16), nullable=False),
        sa.Column("source", sa.String(length=64), nullable=False),
        sa.Column("added_by", sa.String(length=64)),
        sa.Column("note", sa.Text()),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("why", sa.Text()),
        sa.Column("started_on", sa.Date()),
        sa.Column("launched", sa.Boolean(), nullable=False),
        sa.Column("new_company", sa.Boolean(), nullable=False),
        sa.Column("company_id", sa.Integer(), sa.ForeignKey("companies.id")),
        sa.Column("contact_id", sa.Integer(), sa.ForeignKey("contacts.id")),
        sa.Column("calls", sa.Integer(), nullable=False),
        sa.Column("call_after", sa.Date()),
    )
    for column in ("email", "status", "started_on", "company_id", "contact_id"):
        op.create_index(f"ix_leads_{column}", "leads", [column])
    op.create_table(
        "outbound_days",
        *_row(),
        sa.Column("day", sa.Date(), nullable=False, unique=True),
        *(
            sa.Column(c, sa.Integer(), nullable=False)
            for c in ("started", "held", "drafts", "sent", "calls_queued", "replies", "booked")
        ),
        sa.Column("notes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("outbound_days")
    op.drop_table("leads")
