"""参数版本化领域服务。

职责：
* 存量文本参数的不可变快照与带版本数据格式（每次修订一个可回查版本）；
* 存量迁移作业的分批处理、中断恢复与回滚；
* 无法解析的历史简写只登记缺项，绝不替换为默认值；
* 服务端核验新草稿：只允许领用「已确认且无缺项」的可执行输入；
* 评价报告按审定时关联的参数版本读取，迁移与新修订不改变已核定依据；
* 全部写动作写入只追加的审计事件。

所有聚合位于 store 的同一命名空间根文档，一次 ``store.edit`` 事务即可
原子覆盖场次、版本、迁移作业、报告绑定、审计与简写词典。
"""
from __future__ import annotations

import hashlib
import json
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from app.store import Store, store as default_store
from app.versioning.models import (
    DOC_AUDIT,
    DOC_MIGRATIONS,
    DOC_REPORT_BINDINGS,
    DOC_RUNS,
    DOC_SHORTHAND,
    DOC_VERSIONS,
    LEGACY_SEQ,
    MIG_COMPLETED,
    MIG_ROLLED_BACK,
    MIG_RUNNING,
    NS_VERSIONING,
    OWNER_GOVERNANCE,
    OWNER_SUBMITTER,
    REQUIRED_PARAM_KEYS,
    SRC_LEGACY,
    SRC_MANUAL,
    SRC_MIGRATION,
    ST_CONFIRMED,
    ST_DRAFT,
    ST_ROLLED_BACK,
    is_executable,
)
from app.versioning.parser import parse_legacy_text

# ---- 场景固定数据：运行 Y7 的存量文本里含一段手填简写 -----------------------
# ws / wt / sal 是词典内简写；cs 故意不在词典内，制造「无法解析的历史简写」。
SEED_SHORTHAND: dict[str, str] = {
    "ws": "wind_speed",
    "wt": "water_temp",
    "sal": "salinity",
}

LEGACY_TEXTS: dict[str, str] = {
    "Y7": "ws=12.5\nwt=18.2\nsal=33.1\ncs=0.8",
    "Y8": "ws=10.0\nwt=17.5\nsal=32.8\n流速=0.6",
    "Y9": "wind_speed=11.0\nwater_temp=19.0\nsalinity=33.5\ncurrent_speed=0.7",
}

# 迁移过程中数据治理岗补登的简写：让 Y7 的 cs 变得可解析；Y8 的「流速」仍未知。
REPAIRED_SHORTHAND: dict[str, str] = {"cs": "current_speed"}

_BOOTSTRAPED = "bootstrapped"


class Clock:
    """可注入的时钟；演示/测试用确定性时钟，生产用真实 UTC 时间。"""

    def __init__(self, fixed: str | None = None):
        self._fixed = fixed
        self._tick = 0

    def now(self) -> str:
        if self._fixed is None:
            from datetime import datetime, timezone

            return datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._tick += 1
        return f"{self._fixed}T{self._tick:02d}:00:00Z"


def canonical_hash(payload: Any) -> str:
    """对结构化内容计算稳定哈希，作为版本内容指纹与篡改检测证据。"""
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()[:16]


class VersioningError(Exception):
    """领域规则被违反，message 直接面向调用方。"""


class VersioningService:
    def __init__(self, store: Store | None = None, clock: Callable[[], str] | None = None):
        self.store = store or default_store
        self._clock = Clock().now if clock is None else clock

    # ============================ 根文档与事务 ============================
    def _empty_doc(self) -> dict[str, list[dict[str, Any]]]:
        return {
            DOC_RUNS: [], DOC_VERSIONS: [], DOC_MIGRATIONS: [],
            DOC_REPORT_BINDINGS: [], DOC_AUDIT: [], DOC_SHORTHAND: [],
            _BOOTSTRAPED: False,
        }

    def _load(self) -> dict[str, Any]:
        rows = self.store.rows(NS_VERSIONING)
        if not rows:
            doc = self._empty_doc()
            rows.append(doc)
            return doc
        return rows[0]

    @contextmanager
    def _tx(self) -> Iterator[dict[str, Any]]:
        with self.store.edit(NS_VERSIONING):
            yield self._load()

    def _find(self, collection: list[dict[str, Any]], **criteria: Any) -> dict[str, Any] | None:
        return next(
            (row for row in collection if all(row.get(k) == v for k, v in criteria.items())),
            None,
        )

    def _audit(self, doc: dict[str, Any], action: str, actor: str, target: str,
               detail: dict[str, Any]) -> dict[str, Any]:
        events = doc[DOC_AUDIT]
        event = {
            "seq": max((int(e.get("seq", 0)) for e in events), default=0) + 1,
            "at": self._clock(),
            "actor": actor,
            "action": action,
            "target": target,
            "detail": detail,
        }
        events.append(event)
        return event

    def _shorthand(self, doc: dict[str, Any]) -> dict[str, str]:
        return {row["token"]: row["canonical_key"] for row in doc[DOC_SHORTHAND]}

    def _get_run(self, doc: dict[str, Any], run_id: str) -> dict[str, Any]:
        run = self._find(doc[DOC_RUNS], run_id=run_id)
        if run is None:
            raise VersioningError(f"模拟场次 {run_id} 不存在")
        return run

    def _versions_of(self, doc: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
        return sorted(
            (v for v in doc[DOC_VERSIONS] if v["run_id"] == run_id),
            key=lambda v: v["seq"],
        )

    def _next_seq(self, doc: dict[str, Any], run_id: str) -> int:
        return max((v["seq"] for v in self._versions_of(doc, run_id)), default=0) + 1

    def _build_version(
        self, doc: dict[str, Any], run: dict[str, Any], source: str,
        parameters: dict[str, Any], gaps: list[dict[str, Any]], *,
        actor: str, base_version_id: str | None, raw_text: str | None,
        line_evidence: list[dict[str, Any]], note: str,
    ) -> dict[str, Any]:
        seq = self._next_seq(doc, run["run_id"])
        version_id = f"{run['run_id']}-v{seq}"
        version = {
            "version_id": version_id,
            "run_id": run["run_id"],
            "seq": seq,
            "source": source,
            "status": ST_DRAFT if source != SRC_LEGACY else ST_CONFIRMED,
            "base_version_id": base_version_id,
            "parameters": parameters,
            "gaps": gaps,
            "raw_input_text": raw_text if raw_text is not None else run["raw_input_text"],
            "verified_date": run["verified_date"],
            "line_evidence": line_evidence,
            "created_by": actor,
            "created_at": self._clock(),
            "note": note,
        }
        version["content_hash"] = canonical_hash(
            {"parameters": version["parameters"], "gaps": version["gaps"],
             "raw_input_text": version["raw_input_text"],
             "verified_date": version["verified_date"]}
        )
        doc[DOC_VERSIONS].append(version)
        return version

    # ============================ 场景引导 ============================
    def bootstrap(self) -> None:
        """幂等创建版本化命名空间、存量场次快照与历史报告绑定。"""
        self.store.ensure_namespace(NS_VERSIONING)
        with self._tx() as doc:
            if doc.get(_BOOTSTRAPED):
                return
            shorthand_rows = doc[DOC_SHORTHAND]
            known = {row["token"] for row in shorthand_rows}
            for token, key in SEED_SHORTHAND.items():
                if token not in known:
                    shorthand_rows.append({"token": token, "canonical_key": key})

            verified_dates = {"Y7": "2026-08-10", "Y8": "2026-08-11", "Y9": "2026-08-12"}
            for run_id, raw_text in LEGACY_TEXTS.items():
                run = {
                    "run_id": run_id,
                    "topic": f"渤海湾生态模拟 {run_id}",
                    "raw_input_text": raw_text,
                    "verified_date": verified_dates[run_id],
                    "migration_state": "未迁移",
                    "current_version_id": f"{run_id}-v{LEGACY_SEQ}",
                }
                doc[DOC_RUNS].append(run)
                parsed = parse_legacy_text(raw_text, self._shorthand(doc))
                legacy = self._build_version(
                    doc, run, SRC_LEGACY, parsed.parameters, parsed.gaps,
                    actor="系统迁移引导", base_version_id=None,
                    raw_text=raw_text, line_evidence=parsed.lines,
                    note="存量文本参数不可变快照（历史验证版本）",
                )
                run["current_version_id"] = legacy["version_id"]
                self._audit(
                    doc, "LEGACY_SNAPSHOT", "系统迁移引导", legacy["version_id"],
                    {"run_id": run_id, "gap_count": len(legacy["gaps"]),
                     "executable": is_executable(legacy)},
                )

            # 已审定的历史报告 R-401：审定依据固定到 Y7 的 legacy 版本。
            y7_legacy = self._find(doc[DOC_VERSIONS], version_id="Y7-v1")
            binding = {
                "report_id": "R-401",
                "title": "渤海湾 2026 年第三季度海洋环境质量评价报告",
                "report_status": "已审定",
                "run_id": "Y7",
                "bound_version_id": "Y7-v1",
                "bound_content_hash": y7_legacy["content_hash"],
                "finalized_at": "2026-08-15T09:00:00Z",
                "finalized_by": "审定委员会",
            }
            doc[DOC_REPORT_BINDINGS].append(binding)
            self._audit(
                doc, "REPORT_FINALIZE", "审定委员会", "R-401",
                {"run_id": "Y7", "bound_version_id": "Y7-v1",
                 "bound_content_hash": y7_legacy["content_hash"]},
            )
            doc[_BOOTSTRAPED] = True
            self._audit(doc, "BOOTSTRAP", "系统迁移引导", "versioning",
                        {"runs": list(LEGACY_TEXTS)})

    # ============================ 查询 ============================
    def list_runs(self) -> list[dict[str, Any]]:
        with self._tx() as doc:
            return [
                {
                    "run_id": run["run_id"],
                    "topic": run["topic"],
                    "verified_date": run["verified_date"],
                    "migration_state": run["migration_state"],
                    "current_version_id": run["current_version_id"],
                    "raw_input_text": run["raw_input_text"],
                    "versions": [self._version_brief(v) for v in self._versions_of(doc, run["run_id"])],
                }
                for run in doc[DOC_RUNS]
            ]

    def _version_brief(self, version: dict[str, Any]) -> dict[str, Any]:
        return {
            "version_id": version["version_id"],
            "seq": version["seq"],
            "source": version["source"],
            "status": version["status"],
            "executable": is_executable(version),
            "gap_count": len(version["gaps"]),
            "base_version_id": version["base_version_id"],
            "created_by": version["created_by"],
            "created_at": version["created_at"],
            "content_hash": version["content_hash"],
        }

    def get_version(self, version_id: str) -> dict[str, Any]:
        with self._tx() as doc:
            version = self._find(doc[DOC_VERSIONS], version_id=version_id)
            if version is None:
                raise VersioningError(f"参数版本 {version_id} 不存在")
            brief = self._version_brief(version)
            brief.update({
                "parameters": version["parameters"],
                "gaps": version["gaps"],
                "raw_input_text": version["raw_input_text"],
                "verified_date": version["verified_date"],
                "line_evidence": version["line_evidence"],
                "note": version["note"],
            })
            return brief

    def list_versions(self, run_id: str) -> list[dict[str, Any]]:
        with self._tx() as doc:
            self._get_run(doc, run_id)
            return [self._version_brief(v) for v in self._versions_of(doc, run_id)]

    # ============================ 存量迁移 ============================
    def start_migration(self, job_id: str, run_ids: list[str], actor: str) -> dict[str, Any]:
        with self._tx() as doc:
            for run_id in run_ids:
                self._get_run(doc, run_id)
            if self._find(doc[DOC_MIGRATIONS], job_id=job_id) is not None:
                raise VersioningError(f"迁移作业 {job_id} 已存在")
            job = {
                "job_id": job_id,
                "run_ids": list(run_ids),
                "status": MIG_RUNNING,
                "processed": [],
                "pending": list(run_ids),
                "created_by": actor,
                "created_at": self._clock(),
                "interrupted": False,
            }
            doc[DOC_MIGRATIONS].append(job)
            self._audit(doc, "MIGRATION_START", actor, job_id, {"run_ids": run_ids})
            return self._migration_view(doc, job)

    def process_batch(
        self, job_id: str, actor: str, *, fail_after: int | None = None
    ) -> dict[str, Any]:
        """处理迁移作业的下一批场次。

        每个场次在独立事务里提交为检查点；``fail_after`` 达到后，已处理场次
        全部落库，再在事务外上抛中断信号，保证中断不丢检查点、可安全恢复。
        """
        with self._tx() as doc:
            job = self._find(doc[DOC_MIGRATIONS], job_id=job_id)
            if job is None:
                raise VersioningError(f"迁移作业 {job_id} 不存在")
            if job["status"] != MIG_RUNNING:
                raise VersioningError(f"迁移作业 {job_id} 状态为 {job['status']}，无法继续处理")
            pending_snapshot = list(job["pending"])

        processed_now: list[str] = []
        interrupted_view: dict[str, Any] | None = None
        for run_id in pending_snapshot:
            # 单场次单事务：崩溃/中断时只丢当前未提交场次，检查点持久保留。
            with self._tx() as doc:
                job = self._find(doc[DOC_MIGRATIONS], job_id=job_id)
                run = self._get_run(doc, run_id)
                # 已有未回滚的迁移草稿时不重复建版本（恢复时幂等）。
                existing = self._find(
                    doc[DOC_VERSIONS], run_id=run_id, source=SRC_MIGRATION, status=ST_DRAFT,
                )
                if existing is None:
                    parsed = parse_legacy_text(run["raw_input_text"], self._shorthand(doc))
                    draft = self._build_version(
                        doc, run, SRC_MIGRATION, parsed.parameters, parsed.gaps,
                        actor=actor, base_version_id=run["current_version_id"],
                        raw_text=run["raw_input_text"], line_evidence=parsed.lines,
                        note="存量迁移草稿：未知简写保留为缺项，未填默认值",
                    )
                    run["migration_state"] = "迁移中（待补缺项）" if draft["gaps"] else "迁移草稿待确认"
                    self._audit(
                        doc, "MIGRATION_PARSE", actor, draft["version_id"],
                        {"run_id": run_id, "gap_count": len(draft["gaps"]),
                         "gap_codes": [g["code"] for g in draft["gaps"]]},
                    )
                job["pending"].remove(run_id)
                job["processed"].append(run_id)
                processed_now.append(run_id)
                if fail_after is not None and len(processed_now) >= fail_after:
                    job["interrupted"] = True
                    self._audit(
                        doc, "MIGRATION_INTERRUPT", actor, job_id,
                        {"processed": list(job["processed"]), "pending": list(job["pending"])},
                    )
                    interrupted_view = self._migration_view(doc, job)
            # 事务已提交，再在事务外上抛中断信号，避免回滚检查点。
            if interrupted_view is not None:
                raise _MigrationInterrupted(interrupted_view)

        with self._tx() as doc:
            job = self._find(doc[DOC_MIGRATIONS], job_id=job_id)
            job["status"] = MIG_COMPLETED
            job["interrupted"] = False
            self._audit(doc, "MIGRATION_COMPLETE", actor, job_id,
                        {"processed": job["processed"]})
            return self._migration_view(doc, job)

    def resume_migration(self, job_id: str, actor: str) -> dict[str, Any]:
        """从检查点恢复：只处理剩余场次，已处理结果不重复、不丢失。"""
        with self._tx() as doc:
            job = self._find(doc[DOC_MIGRATIONS], job_id=job_id)
            if job is None:
                raise VersioningError(f"迁移作业 {job_id} 不存在")
            if job["status"] != MIG_RUNNING:
                raise VersioningError(f"迁移作业 {job_id} 未处于进行中，无需恢复")
            self._audit(
                doc, "MIGRATION_RESUME", actor, job_id,
                {"processed": list(job["processed"]), "pending": list(job["pending"])},
            )
        return self.process_batch(job_id, actor)

    def rollback_migration(self, job_id: str, actor: str) -> dict[str, Any]:
        """回滚迁移：撤销迁移草稿，legacy 快照与已审定报告依据保持不变。"""
        with self._tx() as doc:
            job = self._find(doc[DOC_MIGRATIONS], job_id=job_id)
            if job is None:
                raise VersioningError(f"迁移作业 {job_id} 不存在")
            if job["status"] == MIG_ROLLED_BACK:
                raise VersioningError(f"迁移作业 {job_id} 已回滚")
            rolled_back: list[str] = []
            for run_id in job["run_ids"]:
                run = self._get_run(doc, run_id)
                for version in self._versions_of(doc, run_id):
                    if version["source"] == SRC_MIGRATION and version["status"] == ST_DRAFT:
                        version["status"] = ST_ROLLED_BACK
                        rolled_back.append(version["version_id"])
                run["migration_state"] = "未迁移"
                run["current_version_id"] = f"{run_id}-v{LEGACY_SEQ}"
            job["status"] = MIG_ROLLED_BACK
            job["interrupted"] = False
            job["pending"] = []
            self._audit(
                doc, "MIGRATION_ROLLBACK", actor, job_id,
                {"rolled_back_versions": rolled_back,
                 "legacy_versions_preserved": [f"{r}-v{LEGACY_SEQ}" for r in job["run_ids"]]},
            )
            return {"job_id": job_id, "status": MIG_ROLLED_BACK,
                    "rolled_back_versions": rolled_back}

    def get_migration(self, job_id: str) -> dict[str, Any]:
        with self._tx() as doc:
            job = self._find(doc[DOC_MIGRATIONS], job_id=job_id)
            if job is None:
                raise VersioningError(f"迁移作业 {job_id} 不存在")
            return self._migration_view(doc, job)

    def _latest_draft(self, doc: dict[str, Any], run_id: str) -> dict[str, Any] | None:
        drafts = [v for v in self._versions_of(doc, run_id) if v["status"] == ST_DRAFT]
        return drafts[-1] if drafts else None

    def _migration_view(self, doc: dict[str, Any], job: dict[str, Any]) -> dict[str, Any]:
        view = {k: v for k, v in job.items()}
        view["remaining_gaps"] = []
        for run_id in job["run_ids"]:
            draft = self._latest_draft(doc, run_id)
            if draft is not None and draft["gaps"]:
                view["remaining_gaps"].append(
                    {"run_id": run_id, "worklist": self._gap_worklist(draft)})
        return view

    # ============================ 简写补登与缺项修复 ============================
    def register_shorthand(self, token: str, canonical_key: str, actor: str) -> dict[str, Any]:
        with self._tx() as doc:
            existing = self._find(doc[DOC_SHORTHAND], token=token)
            if existing is not None:
                if existing["canonical_key"] != canonical_key:
                    raise VersioningError(
                        f"简写 {token} 已登记为 {existing['canonical_key']}，不可改写")
                return dict(existing)
            row = {"token": token, "canonical_key": canonical_key}
            doc[DOC_SHORTHAND].append(row)
            self._audit(doc, "SHORTHAND_REGISTER", actor, token,
                        {"canonical_key": canonical_key})
            return dict(row)

    def repair_draft(self, version_id: str, actor: str) -> dict[str, Any]:
        """用最新简写词典重新解析草稿场次；仍无法解析的简写继续保留为缺项。"""
        with self._tx() as doc:
            version = self._find(doc[DOC_VERSIONS], version_id=version_id)
            if version is None:
                raise VersioningError(f"参数版本 {version_id} 不存在")
            if version["status"] != ST_DRAFT:
                raise VersioningError(f"参数版本 {version_id} 不是草稿，无法修复")
            run = self._get_run(doc, version["run_id"])
            parsed = parse_legacy_text(run["raw_input_text"], self._shorthand(doc))
            before = len(version["gaps"])
            version["parameters"] = parsed.parameters
            version["gaps"] = parsed.gaps
            version["line_evidence"] = parsed.lines
            version["content_hash"] = canonical_hash(
                {"parameters": version["parameters"], "gaps": version["gaps"],
                 "raw_input_text": version["raw_input_text"],
                 "verified_date": version["verified_date"]}
            )
            run["migration_state"] = "迁移中（待补缺项）" if version["gaps"] else "迁移草稿待确认"
            self._audit(
                doc, "DRAFT_REPAIR", actor, version_id,
                {"gap_before": before, "gap_after": len(version["gaps"]),
                 "remaining": [g["raw_line"] for g in version["gaps"]
                               if g["code"] == "UNRESOLVED_SHORTHAND"]},
            )
            return self._version_brief(version)

    # ============================ 人工新稿与服务端核验 ============================
    def _gap_worklist(self, version: dict[str, Any] | None) -> list[dict[str, Any]]:
        if version is None:
            return []
        return [
            {
                "owner": gap["owner"],
                "code": gap["code"],
                "line_no": gap.get("line_no"),
                "raw_line": gap.get("raw_line"),
                "detail": gap["detail"],
                "target_version": version["version_id"],
            }
            for gap in version["gaps"]
        ]

    def submit_manual_draft(
        self, run_id: str, parameters: dict[str, Any], actor: str,
        *, base_version_id: str | None = None,
    ) -> dict[str, Any]:
        """提交人工新参数稿；服务端核验基线，只可领用已确认的可执行输入。"""
        with self._tx() as doc:
            run = self._get_run(doc, run_id)
            base_id = base_version_id or run["current_version_id"]
            base = self._find(doc[DOC_VERSIONS], version_id=base_id)
            if base is None:
                raise VersioningError(f"基线版本 {base_id} 不存在")

            worklist: list[dict[str, Any]] = []
            # 核验 1：基线必须可执行（已确认 + 无缺项）。
            if not is_executable(base):
                reason = "基线版本含缺项" if base["gaps"] else "基线版本尚未确认"
                worklist.append({
                    "owner": OWNER_GOVERNANCE,
                    "code": "BASE_NOT_EXECUTABLE",
                    "line_no": None, "raw_line": None,
                    "detail": f"基线 {base_id} 不可领用：{reason}",
                    "target_version": base_id,
                })
            # 核验 2：已确认基线必须是该场次当前版本（并发/过期基线冲突）。
            if base["status"] == ST_CONFIRMED and base_id != run["current_version_id"]:
                worklist.append({
                    "owner": OWNER_SUBMITTER,
                    "code": "STALE_BASE",
                    "line_no": None, "raw_line": None,
                    "detail": (f"基线 {base_id} 已被 {run['current_version_id']} 取代，"
                               "请基于最新已确认版本重新提交"),
                    "target_version": base_id,
                })

            # 核验 3：新稿自身缺必备参数，归提交人处理，不补默认值。
            gaps = [
                {"code": "MISSING_REQUIRED", "owner": OWNER_SUBMITTER,
                 "line_no": None, "raw_line": None,
                 "detail": f"新稿缺少必备参数 {key}"}
                for key in REQUIRED_PARAM_KEYS if key not in parameters
            ]
            version = self._build_version(
                doc, run, SRC_MANUAL, dict(parameters), gaps,
                actor=actor, base_version_id=base_id, raw_text=None,
                line_evidence=[], note="人工修订草稿",
            )
            worklist.extend(self._gap_worklist(version))
            self._audit(
                doc, "DRAFT_SUBMIT", actor, version["version_id"],
                {"run_id": run_id, "base_version_id": base_id,
                 "accepted": not worklist, "worklist_size": len(worklist)},
            )
            return {
                "accepted": not worklist,
                "version": self._version_brief(version),
                "worklist": worklist,
            }

    def confirm_version(self, version_id: str, actor: str) -> dict[str, Any]:
        """确认草稿为正式版本；仍有缺项则拒绝，并返回待处理责任清单。"""
        with self._tx() as doc:
            version = self._find(doc[DOC_VERSIONS], version_id=version_id)
            if version is None:
                raise VersioningError(f"参数版本 {version_id} 不存在")
            if version["status"] == ST_CONFIRMED:
                raise VersioningError(f"参数版本 {version_id} 已是确认版本，不可重复确认")
            if version["status"] == ST_ROLLED_BACK:
                raise VersioningError(f"参数版本 {version_id} 已回滚，不能确认")
            worklist = self._gap_worklist(version)
            if worklist:
                self._audit(doc, "CONFIRM_REJECT", actor, version_id,
                            {"reason": "版本仍含缺项", "worklist_size": len(worklist)})
                return {"confirmed": False, "version": self._version_brief(version),
                        "worklist": worklist}
            version["status"] = ST_CONFIRMED
            run = self._get_run(doc, version["run_id"])
            previous_current = run["current_version_id"]
            run["current_version_id"] = version_id
            if version["source"] == SRC_MIGRATION:
                run["migration_state"] = "已迁移到版本化格式"
            self._audit(
                doc, "VERSION_CONFIRM", actor, version_id,
                {"run_id": version["run_id"], "supersedes": previous_current,
                 "content_hash": version["content_hash"]},
            )
            return {"confirmed": True, "version": self._version_brief(version),
                    "worklist": []}

    # ============================ 评价报告依据 ============================
    def finalize_report(
        self, report_id: str, title: str, run_id: str, version_id: str, actor: str,
    ) -> dict[str, Any]:
        """审定报告：只允许绑定已确认版本，绑定后固化内容哈希。"""
        with self._tx() as doc:
            self._get_run(doc, run_id)
            version = self._find(doc[DOC_VERSIONS], version_id=version_id)
            if version is None or version["run_id"] != run_id:
                raise VersioningError(f"版本 {version_id} 不属于场次 {run_id}")
            if version["status"] != ST_CONFIRMED:
                raise VersioningError(f"版本 {version_id} 尚未确认，不能作为审定依据")
            if self._find(doc[DOC_REPORT_BINDINGS], report_id=report_id) is not None:
                raise VersioningError(f"报告 {report_id} 已审定，依据不可变更")
            binding = {
                "report_id": report_id,
                "title": title,
                "report_status": "已审定",
                "run_id": run_id,
                "bound_version_id": version_id,
                "bound_content_hash": version["content_hash"],
                "finalized_at": self._clock(),
                "finalized_by": actor,
            }
            doc[DOC_REPORT_BINDINGS].append(binding)
            self._audit(
                doc, "REPORT_FINALIZE", actor, report_id,
                {"run_id": run_id, "bound_version_id": version_id,
                 "bound_content_hash": version["content_hash"]},
            )
            return dict(binding)

    def open_report(self, report_id: str) -> dict[str, Any]:
        """再次调阅报告：按审定时绑定的原版本读取，并核对哈希证据。"""
        with self._tx() as doc:
            binding = self._find(doc[DOC_REPORT_BINDINGS], report_id=report_id)
            if binding is None:
                raise VersioningError(f"报告 {report_id} 不存在或未审定")
            version = self._find(doc[DOC_VERSIONS], version_id=binding["bound_version_id"])
            run = self._find(doc[DOC_RUNS], run_id=binding["run_id"])
            hash_intact = (
                version is not None
                and version["content_hash"] == binding["bound_content_hash"]
            )
            return {
                "report_id": report_id,
                "report_status": binding["report_status"],
                "reads_version": binding["bound_version_id"],
                "version_source": version["source"] if version else None,
                "version_status": version["status"] if version else None,
                "bound_content_hash": binding["bound_content_hash"],
                "current_content_hash": version["content_hash"] if version else None,
                "hash_intact": hash_intact,
                "run_current_version_id": run["current_version_id"],
                "uses_current_version": run["current_version_id"] == binding["bound_version_id"],
                "verified_date_preserved": version["verified_date"] if version else None,
                "raw_input_text_preserved": version["raw_input_text"] if version else None,
                "finalized_at": binding["finalized_at"],
                "finalized_by": binding["finalized_by"],
                "version_detail": self._version_brief(version),
            }

    def list_audit(self) -> list[dict[str, Any]]:
        with self._tx() as doc:
            return sorted((dict(e) for e in doc[DOC_AUDIT]), key=lambda e: e["seq"])


class _MigrationInterrupted(VersioningError):
    """迁移在检查点中断：事务正常提交，调用方据此提示可恢复。"""

    def __init__(self, view: dict[str, Any]):
        super().__init__("迁移在检查点中断，已落库，可恢复")
        self.view = view
