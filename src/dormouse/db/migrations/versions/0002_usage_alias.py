"""usages.alias: the declared name of an aliased package

Revision ID: 0002
Revises: 0001
"""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("usages", sa.Column("alias", sa.String(), nullable=True))
