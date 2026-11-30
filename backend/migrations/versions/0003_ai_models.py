"""Store personal encrypted model configurations."""

from alembic import op
import sqlalchemy as sa


revision = "0003_ai_models"
down_revision = "0002_api_workspace"
branch_labels = None
depends_on = None


def upgrade() -> None:
    metadata = sa.MetaData()
    sa.Table("users", metadata, sa.Column("id", sa.BigInteger, primary_key=True))
    configs = sa.Table(
        "ai_model_configs", metadata,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("model_id", sa.String(160), nullable=False),
        sa.Column("key_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        sa.Column("last_checked_at", sa.DateTime),
        sa.Column("last_check_status", sa.String(20)),
        sa.UniqueConstraint("owner_id", "name", name="uq_ai_model_configs_owner_name"),
        sa.Index("ix_ai_model_configs_owner_id", "owner_id", "id"),
        mysql_engine="InnoDB", mysql_charset="utf8mb4", mysql_collate="utf8mb4_unicode_ci",
    )
    # MySQL DDL commits separately from the Alembic version row.
    configs.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    raise RuntimeError("The AI model migration preserves existing credentials and does not support downgrade")
