"""sending inboxes

Revision ID: b7c1d2e3f4a5
Revises: 3a1be175dcee
Create Date: 2026-12-29 23:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b7c1d2e3f4a5"
down_revision: str | Sequence[str] | None = "3a1be175dcee"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("companies", sa.Column("sender", sa.String(length=320), nullable=True))
    op.add_column("contacts", sa.Column("sender", sa.String(length=320), nullable=True))
    op.add_column("messages", sa.Column("sender", sa.String(length=320), nullable=True))
    op.add_column("messages", sa.Column("rfc822_id", sa.String(length=400), nullable=True))
    op.add_column("messages", sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_messages_sender", "messages", ["sender"])


def downgrade() -> None:
    op.drop_index("ix_messages_sender", table_name="messages")
    op.drop_column("messages", "dispatched_at")
    op.drop_column("messages", "rfc822_id")
    op.drop_column("messages", "sender")
    op.drop_column("contacts", "sender")
    op.drop_column("companies", "sender")
