"""Create the persistent account and session tables on dedicated MySQL."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.mysql import insert


revision = "0001_phase1"
down_revision = None
branch_labels = None
depends_on = None

MYSQL_OPTIONS = {"mysql_engine": "InnoDB", "mysql_charset": "utf8mb4", "mysql_collate": "utf8mb4_unicode_ci"}


def upgrade() -> None:
    bind = op.get_bind()
    metadata = sa.MetaData()
    roles = sa.Table("roles", metadata, sa.Column("name", sa.String(16), primary_key=True), **MYSQL_OPTIONS)
    sa.Table(
        "users", metadata,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("username", sa.String(32, collation="utf8mb4_bin"), nullable=False, unique=True),
        sa.Column("email", sa.String(254, collation="utf8mb4_bin"), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(255), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("updated_at", sa.DateTime, nullable=False),
        **MYSQL_OPTIONS,
    )
    sa.Table(
        "user_roles", metadata,
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("role", sa.String(16), sa.ForeignKey("roles.name"), primary_key=True),
        sa.Index("ix_user_roles_role", "role"),
        **MYSQL_OPTIONS,
    )
    sa.Table(
        "user_sessions", metadata,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True),
        sa.Column("token_digest", sa.String(64), nullable=False, unique=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("expires_at", sa.DateTime, nullable=False),
        sa.Column("revoked_at", sa.DateTime),
        sa.Index("ix_user_sessions_expires_at", "expires_at", "revoked_at"),
        **MYSQL_OPTIONS,
    )
    sa.Table(
        "login_throttles", metadata,
        sa.Column("bucket", sa.String(64), primary_key=True),
        sa.Column("expires_at", sa.DateTime, nullable=False, index=True),
        sa.Column("failures", sa.Integer, nullable=False),
        **MYSQL_OPTIONS,
    )
    sa.Table(
        "login_logs", metadata,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("request_id", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, index=True),
        **MYSQL_OPTIONS,
    )
    sa.Table(
        "audit_logs", metadata,
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("user_id", sa.BigInteger, sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("event", sa.String(32), nullable=False),
        sa.Column("request_id", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False, index=True),
        **MYSQL_OPTIONS,
    )
    # MySQL commits DDL individually. An interrupted initial upgrade can resume
    # without deleting tables and rows it already created.
    metadata.create_all(bind)
    statement = insert(roles).values([{"name": "member"}, {"name": "admin"}])
    bind.execute(statement.on_duplicate_key_update(name=statement.inserted.name))


def downgrade() -> None:
    raise RuntimeError("The initial account migration preserves existing data and does not support downgrade")
