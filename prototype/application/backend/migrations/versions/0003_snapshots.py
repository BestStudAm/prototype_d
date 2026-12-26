"""Store immutable Git snapshots and source files."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "project_snapshots",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("project_id", sa.Uuid(), sa.ForeignKey("projects.id", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("commit_sha", sa.String(64), nullable=False),
        sa.Column("branch", sa.String(255), nullable=False),
        sa.Column("analyzer_version", sa.String(64), nullable=False),
        sa.Column("index_config_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("skipped", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("indexed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("project_id", "commit_sha", "branch", "analyzer_version",
                            "index_config_hash", name="uq_snapshot_revision"),
        sa.UniqueConstraint("project_id", "id", name="uq_snapshot_project_id"),
    )
    op.create_table(
        "source_files",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("snapshot_id", sa.Uuid(),
                  sa.ForeignKey("project_snapshots.id", ondelete="CASCADE"), nullable=False),
        sa.Column("relative_path", sa.String(1024), nullable=False),
        sa.Column("language", sa.String(16), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("source_text", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("line_count", sa.Integer(), nullable=False),
        sa.Column("parse_status", sa.String(24), server_default="pending", nullable=False),
        sa.Column("parse_error", sa.String(255)),
        sa.UniqueConstraint("snapshot_id", "relative_path", name="uq_source_snapshot_path"),
        sa.UniqueConstraint("snapshot_id", "id", name="uq_source_snapshot_id"),
    )


def downgrade() -> None:
    op.drop_table("source_files")
    op.drop_table("project_snapshots")
