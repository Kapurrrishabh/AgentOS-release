"""shared memory: what went to which model, and findings tied to the versions of their files

Revision ID: b4d9e2c7a613
Revises: f3c8a1d5b926
Create Date: 2026-12-26

"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "b4d9e2c7a613"
down_revision: str | Sequence[str] | None = "f3c8a1d5b926"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Only additions, so that an older version still reads everything it knows.
_DECISION_COLUMNS = (
    ("author", sa.String(length=200)),
    ("base_commit", sa.String(length=64)),
    ("accepted_by", sa.String(length=200)),
    ("superseded_by", sa.String(length=36)),
    ("valid_until", sa.DateTime(timezone=True)),
)


def upgrade() -> None:
    op.create_table(
        "context_deliveries",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("thread", sa.String(length=200), nullable=True),
        sa.Column("request_id", sa.String(length=100), nullable=True),
        sa.Column("reader", sa.String(length=200), nullable=False),
        sa.Column("reader_kind", sa.String(length=20), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("form", sa.String(length=20), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("full_bytes", sa.Integer(), nullable=False),
        sa.Column("known_before", sa.String(length=20), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_context_deliveries_thread", "context_deliveries", ["thread", "name"])
    op.create_index(
        "ix_context_deliveries_project", "context_deliveries", ["project_id", "created_at"]
    )
    op.create_index("ix_context_deliveries_task", "context_deliveries", ["task_id"])
    op.create_table(
        "findings",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("project_id", sa.String(length=36), nullable=False),
        sa.Column("task_id", sa.String(length=36), nullable=True),
        sa.Column("kind", sa.String(length=20), nullable=False),
        sa.Column("finding_key", sa.String(length=64), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("files_json", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=False),
        sa.Column("author", sa.String(length=200), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.Column("superseded_by", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"]),
        sa.ForeignKeyConstraint(["task_id"], ["tasks.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "finding_key", name="uq_findings_key"),
    )
    op.create_index("ix_findings_state", "findings", ["project_id", "state"])
    for name, kind in _DECISION_COLUMNS:
        op.add_column("memory_proposals", sa.Column(name, kind, nullable=True))


def downgrade() -> None:
    for name, _kind in reversed(_DECISION_COLUMNS):
        op.drop_column("memory_proposals", name)
    op.drop_index("ix_findings_state", table_name="findings")
    op.drop_table("findings")
    op.drop_index("ix_context_deliveries_task", table_name="context_deliveries")
    op.drop_index("ix_context_deliveries_project", table_name="context_deliveries")
    op.drop_index("ix_context_deliveries_thread", table_name="context_deliveries")
    op.drop_table("context_deliveries")
