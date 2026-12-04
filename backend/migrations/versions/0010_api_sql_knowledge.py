"""Store project database knowledge by connection and target schema."""

from alembic import op
import sqlalchemy as sa


revision = "0010_api_sql_knowledge"
down_revision = "0009_api_project_sql_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_project_database_knowledge",
        sa.Column("database_id", sa.BigInteger(), sa.ForeignKey("api_project_databases.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("scope_key", sa.String(64), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("api_project_database_knowledge")
