from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, DateTime, ForeignKey, Index, JSON, String
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, utc_now


class ApiWorkspaceCase(Base):
    __tablename__ = "api_workspace_cases"
    __table_args__ = (Index("ix_api_workspace_cases_owner_id_id", "owner_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    request: Mapped[dict[str, Any]] = mapped_column(JSON)
    analysis: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    collection_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('api_collections.id', name='fk_api_workspace_cases_collection_id', ondelete='SET NULL'))
    folder_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey('api_folders.id', name='fk_api_workspace_cases_folder_id', ondelete='SET NULL'))
    last_status: Mapped[str | None] = mapped_column(String(16))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime)


class ApiWorkspaceScenario(Base):
    __tablename__ = "api_workspace_scenarios"
    __table_args__ = (Index("ix_api_workspace_scenarios_owner_id_id", "owner_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(80))
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    failure_policy: Mapped[str] = mapped_column(String(10), default='stop', server_default='stop')


class ApiWorkspaceRun(Base):
    __tablename__ = "api_workspace_runs"
    __table_args__ = (
        CheckConstraint('case_id IS NULL OR scenario_id IS NULL', name='ck_api_workspace_runs_max_one_source'),
        Index("ix_api_workspace_runs_owner_id_id", "owner_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    owner_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id", ondelete="CASCADE"))
    case_id: Mapped[int | None] = mapped_column(BigInteger)
    scenario_id: Mapped[int | None] = mapped_column(BigInteger)
    name: Mapped[str] = mapped_column(String(80))
    environment_name: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    status: Mapped[str] = mapped_column(String(16))
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
