"""archive to long-term storage

Revision ID: 0040
Revises: 0039
Create Date: 2026-12-15

D315: the archive folder remembered per server (`archive_locations`), each archive script the
app wrote (`archive_runs`) and each output whose origin the archive took, with its old origin
(`archive_records`).
"""

import sqlalchemy as sa
from alembic import op

revision = "0040"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "archive_locations",
        sa.Column("server_id", sa.String(length=40), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("server_id"),
    )
    op.create_table(
        "archive_runs",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("token", sa.String(length=64), nullable=False),
        sa.Column("server_id", sa.String(length=40), nullable=False),
        sa.Column("location", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("script_path", sa.Text(), nullable=False),
        sa.Column("report_path", sa.Text(), nullable=False),
        sa.Column("plan", sa.JSON(), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "archive_records",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("source_file_id", sa.String(length=32), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.String(length=32), nullable=True),
        sa.Column("old_device", sa.String(length=200), nullable=False),
        sa.Column("old_path", sa.Text(), nullable=False),
        sa.Column("new_device", sa.String(length=200), nullable=False),
        sa.Column("new_path", sa.Text(), nullable=False),
        sa.Column("job_folder", sa.Text(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("differs_from_import", sa.Boolean(), nullable=False),
        sa.Column("entry_id", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["run_id"], ["archive_runs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["source_file_id"], ["source_files.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_archive_records_entry_id", "archive_records", ["entry_id"])
    op.create_index(
        "ix_archive_records_source_file_id", "archive_records", ["source_file_id"], unique=True
    )


def downgrade() -> None:
    op.drop_table("archive_records")
    op.drop_table("archive_runs")
    op.drop_table("archive_locations")
