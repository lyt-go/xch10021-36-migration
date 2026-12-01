"""参数版本化子域的接口契约。"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class MigrationPayload(BaseModel):
    job_id: str
    run_ids: list[str]
    actor: str = "迁移执行器"


class BatchPayload(BaseModel):
    actor: str = "迁移执行器"
    fail_after: int | None = Field(default=None, ge=1)


class ShorthandPayload(BaseModel):
    token: str
    canonical_key: str
    actor: str = "数据治理岗"


class DraftPayload(BaseModel):
    parameters: dict[str, Any] = Field(default_factory=dict)
    actor: str
    base_version_id: str | None = None


class ConfirmPayload(BaseModel):
    actor: str


class ReportPayload(BaseModel):
    report_id: str
    title: str
    run_id: str
    version_id: str
    actor: str
