"""Add hierarchical pool headers table for API workbench."""

from alembic import op
import sqlalchemy as sa


revision = "0007_api_pool_headers"
down_revision = "0006_api_workbench_scopes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "api_pool_headers",
        sa.Column("id", sa.BigInteger(), autoincrement=True, nullable=False),
        sa.Column("owner_id", sa.BigInteger(), nullable=False),
        sa.Column("scope_type", sa.String(length=12), nullable=False),
        sa.Column("scope_id", sa.BigInteger(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("name_lower", sa.String(length=64), nullable=False),
        sa.Column("value", sa.String(length=2048), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default="1", nullable=False),
        sa.Column("description", sa.String(length=200), server_default="", nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "owner_id", "scope_type", "scope_id", "name_lower",
            name="uq_api_pool_header_scope_name",
        ),
    )
    op.create_index(
        "ix_api_pool_headers_owner_scope",
        "api_pool_headers",
        ["owner_id", "scope_type", "scope_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_api_pool_headers_owner_scope", table_name="api_pool_headers")
    op.drop_table("api_pool_headers")