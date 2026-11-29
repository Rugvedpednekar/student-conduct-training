"""Store training completions by user.

Revision ID: 20261129_01
Revises: 20260408_01
"""

import sqlalchemy as sa
from alembic import op

revision = "20261129_01"
down_revision = "20260408_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "training_completions",
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("module_key", sa.String(50), primary_key=True),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("training_completions")
