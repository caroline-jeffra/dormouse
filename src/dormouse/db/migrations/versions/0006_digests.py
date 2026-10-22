"""digests, deliveries, system notices, schedule state and category slugs

Revision ID: 0006
Revises: 0005
"""

import re

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

# Frozen copy of dormouse.db.slugs at this revision.
_RESERVED = {"system", "uncategorized"}
_NOT_SLUG = re.compile(r"[^a-z0-9]+")


def _slug(name: str, taken: set[str]) -> str:
    base = _NOT_SLUG.sub("-", name.lower()).strip("-")[:60].strip("-") or "category"
    slug, n = base, 1
    while slug in taken or slug in _RESERVED:
        n += 1
        slug = f"{base}-{n}"
    return slug


def upgrade() -> None:
    connection = op.get_bind()
    with op.batch_alter_table("categories") as batch:
        batch.add_column(sa.Column("slug", sa.String(), nullable=True))
    taken: set[str] = set()
    rows = connection.execute(sa.text("SELECT id, name FROM categories ORDER BY id")).all()
    for category_id, name in rows:
        slug = _slug(name, taken)
        taken.add(slug)
        connection.execute(
            sa.text("UPDATE categories SET slug = :slug WHERE id = :id"),
            {"slug": slug, "id": category_id},
        )
    with op.batch_alter_table("categories") as batch:
        batch.alter_column("slug", existing_type=sa.String(), nullable=False)
        batch.create_unique_constraint("uq_categories_slug", ["slug"])
    with op.batch_alter_table("repos") as batch:
        batch.add_column(sa.Column("introduced_at", sa.DateTime(), nullable=True))
    op.create_table(
        "digests",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("feed", sa.String(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("rendered_html", sa.Text(), nullable=False),
        sa.Column("rendered_text", sa.Text(), nullable=False),
        sa.Column("finding_ids", sa.JSON(), nullable=False),
        sa.Column("counts", sa.JSON(), nullable=False),
        sa.Column("max_severity", sa.String(), nullable=True),
        sa.Column("empty", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_digests_category_id_categories"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_digests")),
    )
    op.create_index("ix_digests_feed_id", "digests", ["feed", "id"], unique=False)
    op.create_table(
        "deliveries",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("digest_id", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("attempted_at", sa.DateTime(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["digest_id"],
            ["digests.id"],
            name=op.f("fk_deliveries_digest_id_digests"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_deliveries")),
        sa.UniqueConstraint("digest_id", "channel", name="uq_deliveries_digest_channel"),
    )
    op.create_table(
        "notices",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("subject", sa.String(), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("cleared_at", sa.DateTime(), nullable=True),
        sa.Column("published_at", sa.DateTime(), nullable=True),
        sa.Column("cleared_published_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notices")),
        sa.UniqueConstraint("kind", "subject", name="uq_notices_kind"),
    )
    op.create_table(
        "schedule_state",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("job", sa.String(), nullable=False),
        sa.Column("last_run_at", sa.DateTime(), nullable=True),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("retry_at", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_schedule_state")),
        sa.UniqueConstraint("job", name="uq_schedule_state_job"),
    )


def downgrade() -> None:
    op.drop_table("schedule_state")
    op.drop_table("notices")
    op.drop_table("deliveries")
    op.drop_index("ix_digests_feed_id", table_name="digests")
    op.drop_table("digests")
    with op.batch_alter_table("repos") as batch:
        batch.drop_column("introduced_at")
    with op.batch_alter_table("categories") as batch:
        batch.drop_constraint("uq_categories_slug", type_="unique")
        batch.drop_column("slug")
