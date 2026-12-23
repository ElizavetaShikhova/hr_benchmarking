import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("messages", "is_saved")


def downgrade() -> None:
    op.add_column("messages", sa.Column("is_saved", sa.Boolean(), nullable=False, server_default=sa.false()))
