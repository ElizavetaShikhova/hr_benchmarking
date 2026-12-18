import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("users", sa.Column("role", sa.String(16), server_default="user", nullable=False))
    op.create_check_constraint("ck_users_role", "users", "role IN ('super_admin', 'admin', 'user')")
    op.create_index("uq_users_super_admin", "users", ["role"], unique=True,
                    postgresql_where=sa.text("role = 'super_admin'"))
    op.drop_constraint("fk_conversations_user_id", "conversations", type_="foreignkey")
    op.create_foreign_key("fk_conversations_user_id", "conversations", "users", ["user_id"], ["id"],
                          ondelete="SET NULL")


def downgrade() -> None:
    op.drop_constraint("fk_conversations_user_id", "conversations", type_="foreignkey")
    op.create_foreign_key("fk_conversations_user_id", "conversations", "users", ["user_id"], ["id"])
    op.drop_index("uq_users_super_admin", table_name="users")
    op.drop_constraint("ck_users_role", "users", type_="check")
    op.drop_column("users", "role")
