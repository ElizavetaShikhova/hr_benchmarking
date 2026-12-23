from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("employees", "birth_date", nullable=True)
    op.alter_column("employees", "gender", nullable=True)


def downgrade() -> None:
    op.alter_column("employees", "gender", nullable=False)
    op.alter_column("employees", "birth_date", nullable=False)
