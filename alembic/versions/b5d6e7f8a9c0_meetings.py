"""meetings: one row per booked meeting

Revision ID: b5d6e7f8a9c0
Revises: e2a3b4c5d6f7
Create Date: 2026-12-30 16:30:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b5d6e7f8a9c0"
down_revision: str | Sequence[str] | None = "e2a3b4c5d6f7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Meetings booked before this table existed: the deal job holds the time, external_refs the event.
BACKFILL = """
insert into meetings (contact_id, sequence_no, round, event_id, starts_at, status)
select c.id, c.sequence_no, 1, r.external_id, (j.payload->>'starts_at')::timestamptz, 'booked'
from contacts c
join jobs j on j.dedupe_key = 'crm_deal:' || c.id || ':' || c.sequence_no
left join external_refs r on r.key = 'calendar:' || c.id || ':' || c.sequence_no
where c.state = 'booked'
"""


def upgrade() -> None:
    op.create_table(
        "meetings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("contact_id", sa.Integer(), sa.ForeignKey("contacts.id"), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("round", sa.Integer(), nullable=False),
        sa.Column("event_id", sa.String(length=200), nullable=True),
        sa.Column("starts_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("meeting_outcome", sa.String(length=16), nullable=True),
        sa.Column("outcome_by", sa.String(length=64), nullable=True),
        sa.Column("outcome_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("guest_response", sa.String(length=16), nullable=True),
        sa.Column("ae_response", sa.String(length=16), nullable=True),
        sa.UniqueConstraint("contact_id", "sequence_no", "round", name="uq_meetings_round"),
    )
    op.create_index("ix_meetings_contact_id", "meetings", ["contact_id"])
    op.create_index("ix_meetings_starts_at", "meetings", ["starts_at"])
    op.execute(BACKFILL)


def downgrade() -> None:
    op.drop_table("meetings")
