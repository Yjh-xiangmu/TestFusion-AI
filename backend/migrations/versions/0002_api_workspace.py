"""Store personal API cases, scenarios and execution snapshots."""

from alembic import op
import sqlalchemy as sa


revision = "0002_api_workspace"
down_revision = "0001_phase1"
branch_labels = None
depends_on = None

MYSQL_OPTIONS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


def create_workspace_table(name: str, *elements) -> None:
    inspector = sa.inspect(op.get_bind())
    if not inspector.has_table(name):
        op.create_table(name, *elements, **MYSQL_OPTIONS)
    index_name = f"ix_{name}_owner_id_id"
    if not any(index["name"] == index_name for index in inspector.get_indexes(name)):
        op.create_index(index_name, name, ["owner_id", "id"])


def upgrade() -> None:
    create_workspace_table(
        "api_workspace_cases",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("request", sa.JSON, nullable=False),
    )
    create_workspace_table(
        "api_workspace_scenarios",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("steps", sa.JSON, nullable=False),
    )
    create_workspace_table(
        "api_workspace_runs",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("owner_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("case_id", sa.BigInteger),
        sa.Column("scenario_id", sa.BigInteger),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("steps", sa.JSON, nullable=False),
        sa.CheckConstraint("(case_id IS NULL) <> (scenario_id IS NULL)", name="ck_api_workspace_runs_one_source"),
    )


def downgrade() -> None:
    raise RuntimeError("API workspace history is retained and this migration does not support downgrade")
