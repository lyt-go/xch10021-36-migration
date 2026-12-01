"""参数版本化路由：版本、迁移、缺项工作清单与报告依据。

与通用资源路由并列、互不影响。领域拒绝（缺项、基线不可执行等）以
HTTP 400 + 结构化工作清单返回，路由层不做业务判断。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.versioning.schemas import (
    BatchPayload,
    ConfirmPayload,
    DraftPayload,
    MigrationPayload,
    ReportPayload,
    ShorthandPayload,
)
from app.versioning.service import VersioningError, VersioningService, _MigrationInterrupted

router = APIRouter(prefix="/api/versioning", tags=["参数版本化"])
service = VersioningService()


def _guard(call):
    try:
        return call()
    except _MigrationInterrupted as exc:
        return {"ok": True, "interrupted": True, "message": str(exc), "job": exc.view}
    except VersioningError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/bootstrap")
def bootstrap() -> dict:
    service.bootstrap()
    return {"ok": True}


@router.get("/runs")
def list_runs() -> dict:
    return {"items": service.list_runs()}


@router.get("/runs/{run_id}/versions")
def list_versions(run_id: str) -> dict:
    return {"items": _guard(lambda: service.list_versions(run_id))}


@router.get("/versions/{version_id}")
def get_version(version_id: str) -> dict:
    return _guard(lambda: service.get_version(version_id))


@router.post("/migrations")
def start_migration(payload: MigrationPayload) -> dict:
    return _guard(lambda: {"ok": True, "job": service.start_migration(
        payload.job_id, payload.run_ids, payload.actor)})


@router.post("/migrations/{job_id}/batch")
def process_batch(job_id: str, payload: BatchPayload) -> dict:
    return _guard(lambda: {"ok": True, "interrupted": False,
                           "job": service.process_batch(
                               job_id, payload.actor, fail_after=payload.fail_after)})


@router.post("/migrations/{job_id}/resume")
def resume_migration(job_id: str, payload: BatchPayload) -> dict:
    return _guard(lambda: {"ok": True, "interrupted": False,
                           "job": service.resume_migration(job_id, payload.actor)})


@router.post("/migrations/{job_id}/rollback")
def rollback_migration(job_id: str, payload: ConfirmPayload) -> dict:
    return _guard(lambda: {"ok": True,
                           "rollback": service.rollback_migration(job_id, payload.actor)})


@router.get("/migrations/{job_id}")
def get_migration(job_id: str) -> dict:
    return _guard(lambda: {"job": service.get_migration(job_id)})


@router.post("/shorthand")
def register_shorthand(payload: ShorthandPayload) -> dict:
    return _guard(lambda: {"ok": True,
                           "shorthand": service.register_shorthand(
                               payload.token, payload.canonical_key, payload.actor)})


@router.post("/versions/{version_id}/repair")
def repair_draft(version_id: str, payload: ConfirmPayload) -> dict:
    return _guard(lambda: {"ok": True,
                           "version": service.repair_draft(version_id, payload.actor)})


@router.post("/runs/{run_id}/drafts")
def submit_manual_draft(run_id: str, payload: DraftPayload) -> dict:
    return _guard(lambda: service.submit_manual_draft(
        run_id, payload.parameters, payload.actor,
        base_version_id=payload.base_version_id))


@router.post("/versions/{version_id}/confirm")
def confirm_version(version_id: str, payload: ConfirmPayload) -> dict:
    return _guard(lambda: service.confirm_version(version_id, payload.actor))


@router.post("/reports")
def finalize_report(payload: ReportPayload) -> dict:
    return _guard(lambda: {"ok": True,
                           "binding": service.finalize_report(
                               payload.report_id, payload.title, payload.run_id,
                               payload.version_id, payload.actor)})


@router.get("/reports/{report_id}")
def open_report(report_id: str) -> dict:
    return _guard(lambda: service.open_report(report_id))


@router.get("/audit")
def list_audit() -> dict:
    return {"items": service.list_audit()}
