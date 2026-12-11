import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversations", sa.Column("yandex_conversation_id", sa.String(), nullable=True))
    op.create_unique_constraint("uq_conversations_yandex_conversation_id", "conversations", ["yandex_conversation_id"])


def downgrade() -> None:
    op.drop_constraint("uq_conversations_yandex_conversation_id", "conversations", type_="unique")
    op.drop_column("conversations", "yandex_conversation_id")
