from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, Boolean, DateTime, ForeignKey, Index, Integer, JSON, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import MEDIUMBLOB
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, utc_now


class ApiCollection(Base):
    __tablename__ = 'api_collections'
    __table_args__ = (UniqueConstraint('owner_id', 'name', name='uq_api_collections_owner_name'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))


class ApiFolder(Base):
    __tablename__ = 'api_folders'
    __table_args__ = (UniqueConstraint('collection_id', 'name', name='uq_api_folders_collection_name'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    collection_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('api_collections.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))


class ApiProjectDatabase(Base):
    __tablename__ = 'api_project_databases'
    __table_args__ = (
        UniqueConstraint('owner_id', 'collection_id', 'name', name='uq_api_project_databases_name'),
        Index('ix_api_project_databases_collection_id', 'collection_id'),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    collection_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('api_collections.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))
    db_type: Mapped[str] = mapped_column(String(16), server_default='mysql')
    host: Mapped[str] = mapped_column(String(255))
    port: Mapped[int] = mapped_column(Integer, server_default='3306')
    database_name: Mapped[str] = mapped_column(String(128))
    username: Mapped[str] = mapped_column(String(128))
    encrypted_password: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(String(200), server_default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class ApiProjectDatabaseRun(Base):
    __tablename__ = 'api_project_database_runs'
    __table_args__ = (Index('ix_api_db_runs_connection_id', 'database_id', 'id'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    database_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('api_project_databases.id', ondelete='CASCADE'))
    status: Mapped[str] = mapped_column(String(12))
    mode: Mapped[str] = mapped_column(String(12))
    result_count: Mapped[int] = mapped_column(Integer)
    duration_ms: Mapped[int] = mapped_column(Integer)
    encrypted_snapshot: Mapped[bytes] = mapped_column(LargeBinary().with_variant(MEDIUMBLOB(), 'mysql'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)


class ApiProjectDatabaseKnowledge(Base):
    __tablename__ = 'api_project_database_knowledge'

    database_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey('api_project_databases.id', ondelete='CASCADE'), primary_key=True,
    )
    scope_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer)
    content: Mapped[dict[str, Any]] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class ApiEnvironment(Base):
    __tablename__ = 'api_environments'
    __table_args__ = (UniqueConstraint('owner_id', 'name', name='uq_api_environments_owner_name'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))
    target_id: Mapped[str] = mapped_column(String(40))
    variables: Mapped[bytes] = mapped_column(LargeBinary())


class ApiWorkspaceVariables(Base):
    __tablename__ = 'api_workspace_variables'

    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    variables: Mapped[bytes] = mapped_column(LargeBinary())


class ApiDataset(Base):
    __tablename__ = 'api_datasets'
    __table_args__ = (UniqueConstraint('owner_id', 'name', name='uq_api_datasets_owner_name'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))
    rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    scope_type: Mapped[str] = mapped_column(String(12), default='global', server_default='global')
    scope_id: Mapped[int] = mapped_column(BigInteger, default=0, server_default='0')
    category: Mapped[str] = mapped_column(String(48), default='默认分类', server_default='默认分类')
    delimiter: Mapped[str] = mapped_column(String(1), default=',', server_default=',')
    has_header: Mapped[bool] = mapped_column(Boolean, default=True, server_default='1')
    read_mode: Mapped[str] = mapped_column(String(12), default='sequential', server_default='sequential')


class ApiPoolVariable(Base):
    __tablename__ = 'api_pool_variables'
    __table_args__ = (UniqueConstraint('owner_id', 'scope_type', 'scope_id', 'name', name='uq_api_pool_scope_name'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    scope_type: Mapped[str] = mapped_column(String(12))
    scope_id: Mapped[int] = mapped_column(BigInteger)
    category: Mapped[str] = mapped_column(String(48))
    name: Mapped[str] = mapped_column(String(32))
    source_type: Mapped[str] = mapped_column(String(12))
    value: Mapped[bytes | None] = mapped_column(LargeBinary)
    rule_config: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    description: Mapped[str] = mapped_column(String(200))
    secret: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now, onupdate=utc_now)


class ApiPoolCategory(Base):
    __tablename__ = 'api_pool_categories'
    __table_args__ = (UniqueConstraint('owner_id', 'scope_type', 'scope_id', 'name', name='uq_api_pool_category'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    scope_type: Mapped[str] = mapped_column(String(12))
    scope_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(48))


class ApiRegressionTemplate(Base):
    __tablename__ = 'api_regression_templates'
    __table_args__ = (
        UniqueConstraint('owner_id', 'name', name='uq_api_regression_templates_owner_name'),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))
    config: Mapped[dict[str, Any]] = mapped_column(JSON)


class ApiBatchJob(Base):
    __tablename__ = 'api_batch_jobs'
    __table_args__ = (
        Index('ix_api_batch_jobs_owner_id_id', 'owner_id', 'id'),
        Index('ix_api_batch_jobs_status_id', 'status', 'id'),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(80))
    environment_id: Mapped[int | None] = mapped_column(BigInteger)
    environment_name: Mapped[str | None] = mapped_column(String(80))
    dataset_name: Mapped[str | None] = mapped_column(String(80))
    plan: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    data_rows: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    failure_policy: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(16), default='queued')
    total: Mapped[int] = mapped_column(Integer)
    remaining_timeout_seconds: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime)
    lease_token: Mapped[str | None] = mapped_column(String(32))
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    message: Mapped[str | None] = mapped_column(String(200))


class ApiBatchResult(Base):
    __tablename__ = 'api_batch_results'

    job_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('api_batch_jobs.id', ondelete='CASCADE'), primary_key=True)
    row_number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    step_number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    case_id: Mapped[int] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
    live_values: Mapped[bytes | None] = mapped_column(LargeBinary)


class ApiBugDraft(Base):
    __tablename__ = 'api_bug_drafts'
    __table_args__ = (UniqueConstraint('owner_id', 'source', name='uq_api_bug_drafts_owner_source'),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey('users.id', ondelete='CASCADE'))
    source: Mapped[str] = mapped_column(String(100))
    title: Mapped[str] = mapped_column(String(120))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSON)
