"""Store encrypted SQL workbench history records per database connection."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import mysql


revision = "0009_api_project_sql_runs"
down_revision = "0008_api_project_databases"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_project_database_runs",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("database_id", sa.BigInteger(), sa.ForeignKey("api_project_databases.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("mode", sa.String(12), nullable=False),
        sa.Column("result_count", sa.Integer(), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column("encrypted_snapshot", mysql.MEDIUMBLOB(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_api_db_runs_connection_id", "api_project_database_runs", ["database_id", "id"])


def downgrade() -> None:
    op.drop_table("api_project_database_runs")
