"""initial schema

Revision ID: 0001
Revises:
"""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "categories",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_categories")),
        sa.UniqueConstraint("name", name=op.f("uq_categories_name")),
    )
    op.create_table(
        "scan_dirs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("host_path", sa.String(), nullable=False),
        sa.Column("added_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scan_dirs")),
        sa.UniqueConstraint("host_path", name=op.f("uq_scan_dirs_host_path")),
    )
    op.create_table(
        "repos",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("identity", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("remote_url", sa.String(), nullable=True),
        sa.Column("tracked", sa.Boolean(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=True),
        sa.Column("scan_dir_id", sa.Integer(), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_scanned_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["categories.id"],
            name=op.f("fk_repos_category_id_categories"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["scan_dir_id"],
            ["scan_dirs.id"],
            name=op.f("fk_repos_scan_dir_id_scan_dirs"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repos")),
        sa.UniqueConstraint("identity", name=op.f("uq_repos_identity")),
    )
    op.create_table(
        "repo_locations",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("host_path", sa.String(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_fetch_at", sa.DateTime(), nullable=True),
        sa.Column("missing", sa.Boolean(), nullable=False),
        sa.ForeignKeyConstraint(
            ["repo_id"],
            ["repos.id"],
            name=op.f("fk_repo_locations_repo_id_repos"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_repo_locations")),
        sa.UniqueConstraint("host_path", name=op.f("uq_repo_locations_host_path")),
    )
    with op.batch_alter_table("repo_locations", schema=None) as batch_op:
        batch_op.create_index(batch_op.f("ix_repo_locations_repo_id"), ["repo_id"], unique=False)

    op.create_table(
        "snapshots",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("sha", sa.String(), nullable=False),
        sa.Column("content_hash", sa.String(), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("scanned_at", sa.DateTime(), nullable=False),
        sa.Column("ingested_at", sa.DateTime(), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_snapshots_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_snapshots")),
    )
    with op.batch_alter_table("snapshots", schema=None) as batch_op:
        batch_op.create_index("ix_snapshots_repo_id_id", ["repo_id", "id"], unique=False)

    op.create_table(
        "usages",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("repo_id", sa.Integer(), nullable=False),
        sa.Column("snapshot_id", sa.Integer(), nullable=False),
        sa.Column("ecosystem", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("product", sa.String(), nullable=True),
        sa.Column("source_kind", sa.String(), nullable=False),
        sa.Column("version", sa.String(), nullable=False),
        sa.Column("version_raw", sa.String(), nullable=True),
        sa.Column("constraint", sa.String(), nullable=True),
        sa.Column("locked", sa.Boolean(), nullable=False),
        sa.Column("manifest_path", sa.String(), nullable=False),
        sa.Column("lockfile_path", sa.String(), nullable=True),
        sa.Column("direct", sa.Boolean(), nullable=False),
        sa.Column("scope", sa.String(), nullable=False),
        sa.Column("depth", sa.Integer(), nullable=True),
        sa.Column("origin", sa.String(), nullable=True),
        sa.Column("origin_kind", sa.String(), nullable=True),
        sa.Column("pin", sa.String(), nullable=True),
        sa.Column("pin_ref", sa.String(), nullable=True),
        sa.Column("unresolved", sa.Boolean(), nullable=False),
        sa.Column("raw", sa.String(), nullable=True),
        sa.Column("registry", sa.String(), nullable=True),
        sa.Column("repository", sa.String(), nullable=True),
        sa.Column("tag", sa.String(), nullable=True),
        sa.Column("digest", sa.String(), nullable=True),
        sa.ForeignKeyConstraint(
            ["repo_id"], ["repos.id"], name=op.f("fk_usages_repo_id_repos"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["snapshot_id"],
            ["snapshots.id"],
            name=op.f("fk_usages_snapshot_id_snapshots"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_usages")),
        sa.UniqueConstraint(
            "snapshot_id",
            "ecosystem",
            "name",
            "manifest_path",
            "scope",
            "kind",
            "role",
            "version",
            name="uq_usages_key",
        ),
    )
    with op.batch_alter_table("usages", schema=None) as batch_op:
        batch_op.create_index("ix_usages_ecosystem_name", ["ecosystem", "name"], unique=False)
        batch_op.create_index(batch_op.f("ix_usages_repo_id"), ["repo_id"], unique=False)


def downgrade() -> None:
    with op.batch_alter_table("usages", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_usages_repo_id"))
        batch_op.drop_index("ix_usages_ecosystem_name")

    op.drop_table("usages")
    with op.batch_alter_table("snapshots", schema=None) as batch_op:
        batch_op.drop_index("ix_snapshots_repo_id_id")

    op.drop_table("snapshots")
    with op.batch_alter_table("repo_locations", schema=None) as batch_op:
        batch_op.drop_index(batch_op.f("ix_repo_locations_repo_id"))

    op.drop_table("repo_locations")
    op.drop_table("repos")
    op.drop_table("scan_dirs")
    op.drop_table("categories")
