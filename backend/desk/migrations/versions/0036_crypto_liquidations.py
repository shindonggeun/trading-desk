"""Bitcoin liquidation minute buckets and socket-alive minutes (#1268)."""

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "crypto_liq_minutes",
        sa.Column("symbol", sa.String(8), primary_key=True),
        sa.Column("minute", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("exchange", sa.String(12), primary_key=True),
        sa.Column("side", sa.String(5), primary_key=True),
        sa.Column("usd", sa.Float(), nullable=False),
        sa.Column("n", sa.Integer(), nullable=False),
    )
    op.create_table(
        "crypto_liq_alive",
        sa.Column("symbol", sa.String(8), primary_key=True),
        sa.Column("minute", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("exchange", sa.String(12), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("crypto_liq_alive")
    op.drop_table("crypto_liq_minutes")
