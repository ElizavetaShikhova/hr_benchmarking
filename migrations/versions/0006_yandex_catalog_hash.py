import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("yandex_catalog_hash", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("conversations", "yandex_catalog_hash")
