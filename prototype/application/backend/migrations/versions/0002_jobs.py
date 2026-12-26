"""Create the PostgreSQL job queue."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0002"
down_revision: str = "0001"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_unique_constraint("uq_projects_id_owner", "projects", ["id", "owner_id"])
    op.create_table(
        "jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("job_type", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("progress", sa.Integer(), server_default="0", nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("result", JSONB(none_as_null=True)),
        sa.Column("error_message", sa.String(255)),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False),
        sa.Column("next_run_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("lease_token", sa.Uuid()),
        sa.Column("locked_until", sa.DateTime(timezone=True)),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(),
                  nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_jobs")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_jobs_user_id_users"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id", "user_id"], ["projects.id", "projects.owner_id"],
                                name="fk_jobs_project_owner", ondelete="CASCADE"),
        sa.UniqueConstraint("user_id", "project_id", "job_type", "idempotency_key",
                            name="uq_jobs_idempotency"),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'retry_wait', 'completed', 'failed', 'cancelled')",
            name=op.f("ck_jobs_status"),
        ),
        sa.CheckConstraint("progress BETWEEN 0 AND 100", name=op.f("ck_jobs_progress")),
        sa.CheckConstraint("max_attempts BETWEEN 1 AND 10 AND attempts BETWEEN 0 AND max_attempts",
                           name=op.f("ck_jobs_attempts")),
        sa.CheckConstraint(
            "(status = 'running' AND lease_token IS NOT NULL AND locked_until IS NOT NULL) "
            "OR (status <> 'running' AND lease_token IS NULL AND locked_until IS NULL)",
            name=op.f("ck_jobs_lease"),
        ),
    )
    op.create_index("ix_jobs_ready", "jobs", ["next_run_at", "created_at", "id"],
                    postgresql_where=sa.text("status IN ('pending', 'retry_wait')"))
    op.create_index("ix_jobs_expired", "jobs", ["locked_until"],
                    postgresql_where=sa.text("status = 'running'"))
    op.create_index("ix_jobs_project_owner", "jobs", ["project_id", "user_id"])


def downgrade() -> None:
    op.drop_table("jobs")
    op.drop_constraint("uq_projects_id_owner", "projects", type_="unique")
