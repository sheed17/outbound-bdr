"""booking columns: messages.book_at, companies.bdr

Revision ID: c9e4f5a6b7d8
Revises: b7c1d2e3f4a5
Create Date: 2026-12-30 12:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c9e4f5a6b7d8"
down_revision: str | Sequence[str] | None = "b7c1d2e3f4a5"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("messages", sa.Column("book_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("companies", sa.Column("bdr", sa.String(length=200), nullable=True))


def downgrade() -> None:
    op.drop_column("companies", "bdr")
    op.drop_column("messages", "book_at")
