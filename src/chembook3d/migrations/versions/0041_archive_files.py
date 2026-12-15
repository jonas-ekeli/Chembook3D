"""the SHA-256 of every file of an archived job

Revision ID: 0041
Revises: 0040
Create Date: 2026-12-15

D315d, A231: an apply keeps each file of the jobs it took (`archive_files`: its source on the
server, its place in the archive and the SHA-256 both had in the report), so the delete script
can list a job's sibling files with the sum to check them against. An apply made before this
revision has none: its delete script lists the outputs only (their sum is on the record).
"""

import sqlalchemy as sa
from alembic import op

revision = "0041"
down_revision = "0040"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "archive_files",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("entry_id", sa.Integer(), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("job_folder", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("destination", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["archive_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_archive_files_entry_id", "archive_files", ["entry_id"])


def downgrade() -> None:
    op.drop_index("ix_archive_files_entry_id", table_name="archive_files")
    op.drop_table("archive_files")
