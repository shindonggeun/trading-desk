"""Index the listing's Yahoo ticker: Universe.lookup reads it on every name lookup (#1396)."""

from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_instruments_yahoo", "instruments", ["yahoo"])


def downgrade() -> None:
    op.drop_index("ix_instruments_yahoo", table_name="instruments")
