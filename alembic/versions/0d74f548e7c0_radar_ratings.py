"""radar ratings: people's worth-contacting verdicts, and each item's feeds

Revision ID: 0d74f548e7c0
Revises: b2b887349e61
Create Date: 2026-12-30 22:00:00

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0d74f548e7c0"
down_revision: str | Sequence[str] | None = "b2b887349e61"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")


def upgrade() -> None:
    op.add_column("radar_items", sa.Column("sources", JSONB, server_default="[]", nullable=False))
    op.create_table(
        "radar_ratings",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column(
            "item_id", sa.Integer(), sa.ForeignKey("radar_items.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("rater", sa.String(length=32), nullable=False),
        sa.Column("good", sa.Boolean(), nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=True),
        sa.Column("rated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("item_id", "rater", name="uq_radar_ratings_item_rater"),
    )


def downgrade() -> None:
    op.drop_table("radar_ratings")
    op.drop_column("radar_items", "sources")
