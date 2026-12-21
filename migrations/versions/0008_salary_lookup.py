from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

INDEX_NAME = "ix_salary_history_employment_effective_from_id"


def upgrade() -> None:
    op.create_index(INDEX_NAME, "salary_history", ["employment_id", "effective_from", "id"])


def downgrade() -> None:
    op.drop_index(INDEX_NAME, table_name="salary_history")
