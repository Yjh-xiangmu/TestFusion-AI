"""Store external MySQL connections for API workbench projects."""

from alembic import op
import sqlalchemy as sa


revision = "0008_api_project_databases"
down_revision = "0007_api_pool_headers"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_project_databases",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.BigInteger(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("collection_id", sa.BigInteger(), sa.ForeignKey("api_collections.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("db_type", sa.String(16), server_default="mysql", nullable=False),
        sa.Column("host", sa.String(255), nullable=False),
        sa.Column("port", sa.Integer(), server_default="3306", nullable=False),
        sa.Column("database_name", sa.String(128), nullable=False),
        sa.Column("username", sa.String(128), nullable=False),
        sa.Column("encrypted_password", sa.Text(), nullable=False),
        sa.Column("description", sa.String(200), server_default="", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("owner_id", "collection_id", "name", name="uq_api_project_databases_name"),
    )
    op.create_index("ix_api_project_databases_collection_id", "api_project_databases", ["collection_id"])


def downgrade() -> None:
    op.drop_table("api_project_databases")
