"""参数版本化子域的单元测试（标准库 unittest，临时 SQLite 隔离）。

运行：cd backend && .venv/bin/python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import tempfile
import unittest

from app.store import Store
from app.versioning.models import (
    DOC_VERSIONS,
    MIG_COMPLETED,
    MIG_ROLLED_BACK,
    MIG_RUNNING,
    OWNER_GOVERNANCE,
    OWNER_SUBMITTER,
    ST_CONFIRMED,
    ST_DRAFT,
    ST_ROLLED_BACK,
    is_executable,
)
from app.versioning.service import (
    REPAIRED_SHORTHAND,
    VersioningError,
    VersioningService,
    _MigrationInterrupted,
)


class VersioningTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "versioning-test.sqlite3")
        self.store = Store(path=self.db_path)  # type: ignore[call-arg]
        self.clock = _FixedClock("2026-12-01")
        self.svc = VersioningService(self.store, clock=self.clock.factory())
        self.svc.bootstrap()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    # -- 工具 ----------------------------------------------------------
    def _version(self, version_id: str) -> dict:
        return next(v for v in self.store.rows("versioning")[0][DOC_VERSIONS]
                    if v["version_id"] == version_id)

    # -- 用例 ----------------------------------------------------------
    def test_bootstrap_creates_legacy_snapshots_and_preserves_evidence(self):
        runs = {r["run_id"]: r for r in self.svc.list_runs()}
        self.assertEqual(set(runs), {"Y7", "Y8", "Y9"})
        # 原始输入文本与验证日期逐字保留。
        y7 = runs["Y7"]
        self.assertIn("cs=0.8", y7["raw_input_text"])
        self.assertEqual(y7["verified_date"], "2026-08-10")
        legacy = self._version("Y7-v1")
        self.assertEqual(legacy["source"], "legacy")
        self.assertEqual(legacy["status"], ST_CONFIRMED)
        self.assertEqual(legacy["verified_date"], "2026-08-10")

    def test_unknown_shorthand_becomes_gap_not_default(self):
        y7 = self._version("Y7-v1")
        gap_lines = [g["raw_line"] for g in y7["gaps"] if g["code"] == "UNRESOLVED_SHORTHAND"]
        self.assertIn("cs=0.8", gap_lines)
        # 未解析的值绝不出现在结构化参数里（没有被默认值顶替）。
        self.assertNotIn("current_speed", y7["parameters"])
        # 已知简写被正确展开。
        self.assertEqual(y7["parameters"]["wind_speed"], 12.5)
        # 含缺项的 legacy 快照是历史证据，但不可执行。
        self.assertFalse(is_executable(y7))
        # Y9 全量可解析，legacy 快照可执行（兼容未迁移旧参数）。
        self.assertTrue(is_executable(self._version("Y9-v1")))

    def test_report_opens_against_bound_legacy_version(self):
        evidence = self.svc.open_report("R-401")
        self.assertEqual(evidence["reads_version"], "Y7-v1")
        self.assertTrue(evidence["hash_intact"])
        self.assertEqual(evidence["version_source"], "legacy")
        self.assertEqual(evidence["verified_date_preserved"], "2026-08-10")
        self.assertIn("cs=0.8", evidence["raw_input_text_preserved"])

    def test_server_rejects_draft_based_on_non_executable_legacy(self):
        # 场景：另一人在迁移未完成时提交同场次（Y7）新参数。
        result = self.svc.submit_manual_draft(
            "Y7", {"wind_speed": 13.0}, "分析员乙")
        self.assertFalse(result["accepted"])
        owners = {item["owner"] for item in result["worklist"]}
        codes = {item["code"] for item in result["worklist"]}
        self.assertIn(OWNER_GOVERNANCE, owners)   # 基线缺项归数据治理岗
        self.assertIn(OWNER_SUBMITTER, owners)    # 新稿缺参数归提交人
        self.assertIn("BASE_NOT_EXECUTABLE", codes)
        self.assertIn("MISSING_REQUIRED", codes)
        # 被拒稿仍登记为草稿版本，可回查，但不可执行。
        draft = self._version(result["version"]["version_id"])
        self.assertEqual(draft["status"], ST_DRAFT)
        self.assertFalse(is_executable(draft))

    def test_migration_interrupt_resume_is_idempotent(self):
        self.svc.start_migration("MIG-1", ["Y7", "Y8"], "迁移执行器甲")
        with self.assertRaises(_MigrationInterrupted):
            self.svc.process_batch("MIG-1", "迁移执行器甲", fail_after=1)
        checkpoint = self.svc.get_migration("MIG-1")
        self.assertEqual(checkpoint["status"], MIG_RUNNING)
        self.assertEqual(checkpoint["processed"], ["Y7"])
        self.assertEqual(checkpoint["pending"], ["Y8"])
        # 中断点上已生成 Y7 迁移草稿且带缺项。
        self.assertEqual(self._version("Y7-v2")["status"], ST_DRAFT)
        self.assertTrue(self._version("Y7-v2")["gaps"])

        # 恢复：只处理剩余 Y8，Y7 不重复建版本。
        resumed = self.svc.resume_migration("MIG-1", "迁移执行器甲")
        self.assertEqual(resumed["status"], MIG_COMPLETED)
        self.assertEqual(resumed["processed"], ["Y7", "Y8"])
        self.assertEqual(resumed["pending"], [])
        versions = [v["version_id"] for v in self.svc.list_versions("Y7")]
        self.assertEqual(versions, ["Y7-v1", "Y7-v2"])  # 无重复草稿

    def test_one_resolvable_one_unknown_after_repair(self):
        self.svc.start_migration("MIG-2", ["Y7", "Y8"], "迁移执行器甲")
        self.svc.process_batch("MIG-2", "迁移执行器甲")
        # 数据治理岗补登 cs 简写（让历史项可解析）；「流速」仍未知。
        self.svc.register_shorthand("cs", REPAIRED_SHORTHAND["cs"], "数据治理岗")
        y7 = self.svc.repair_draft("Y7-v2", "数据治理岗")
        self.assertEqual(y7["gap_count"], 0)
        # 草稿即使无缺项也仍需确认，确认后才成为可执行输入。
        self.assertFalse(y7["executable"])
        y8 = self.svc.repair_draft("Y8-v2", "数据治理岗")
        unknown = [g for g in self._version("Y8-v2")["gaps"]
                   if g["code"] == "UNRESOLVED_SHORTHAND"]
        self.assertEqual([g["raw_line"] for g in unknown], ["流速=0.6"])
        # 含未知项的 Y8 草稿确认被拒，工作清单指向数据治理岗。
        rejected = self.svc.confirm_version("Y8-v2", "审定人")
        self.assertFalse(rejected["confirmed"])
        self.assertTrue(all(i["owner"] == OWNER_GOVERNANCE for i in rejected["worklist"]))
        # 无缺项的 Y7 草稿可确认，确认后可执行。
        confirmed = self.svc.confirm_version("Y7-v2", "审定人")
        self.assertTrue(confirmed["confirmed"])
        self.assertTrue(confirmed["version"]["executable"])

    def test_rollback_restores_legacy_and_keeps_report_basis(self):
        self.svc.start_migration("MIG-3", ["Y7"], "迁移执行器甲")
        self.svc.process_batch("MIG-3", "迁移执行器甲")
        result = self.svc.rollback_migration("MIG-3", "迁移执行器甲")
        self.assertEqual(result["rolled_back_versions"], ["Y7-v2"])
        self.assertEqual(self._version("Y7-v2")["status"], ST_ROLLED_BACK)
        job = self.svc.get_migration("MIG-3")
        self.assertEqual(job["status"], MIG_ROLLED_BACK)
        # 场次当前版本回到 legacy，报告仍绑定原版本且哈希一致。
        y7 = next(r for r in self.svc.list_runs() if r["run_id"] == "Y7")
        self.assertEqual(y7["current_version_id"], "Y7-v1")
        self.assertEqual(y7["migration_state"], "未迁移")
        evidence = self.svc.open_report("R-401")
        self.assertEqual(evidence["reads_version"], "Y7-v1")
        self.assertTrue(evidence["hash_intact"])

    def test_manual_draft_on_executable_base_confirms_and_supersedes(self):
        params = {"wind_speed": 11.5, "water_temp": 19.1,
                  "salinity": 33.6, "current_speed": 0.72}
        result = self.svc.submit_manual_draft("Y9", params, "分析员乙")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["worklist"], [])
        version_id = result["version"]["version_id"]
        confirmed = self.svc.confirm_version(version_id, "审定人")
        self.assertTrue(confirmed["confirmed"])
        y9 = next(r for r in self.svc.list_runs() if r["run_id"] == "Y9")
        self.assertEqual(y9["current_version_id"], version_id)

    def test_stale_base_detected_after_supersede(self):
        params = {"wind_speed": 11.5, "water_temp": 19.1,
                  "salinity": 33.6, "current_speed": 0.72}
        first = self.svc.submit_manual_draft("Y9", params, "分析员乙")
        self.svc.confirm_version(first["version"]["version_id"], "审定人")
        # 再基于已被取代的 Y9-v1 提交，应报 STALE_BASE。
        stale = self.svc.submit_manual_draft(
            "Y9", params, "分析员乙", base_version_id="Y9-v1")
        self.assertFalse(stale["accepted"])
        self.assertIn("STALE_BASE", {i["code"] for i in stale["worklist"]})

    def test_finalize_report_requires_confirmed_version(self):
        with self.assertRaises(VersioningError):
            self.svc.finalize_report("R-999", "草稿报告", "Y7", "Y7-v2", "审定人")

    def test_audit_trail_is_append_only_and_sequential(self):
        events = self.svc.list_audit()
        seqs = [e["seq"] for e in events]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        actions = {e["action"] for e in events}
        self.assertIn("LEGACY_SNAPSHOT", actions)
        self.assertIn("REPORT_FINALIZE", actions)


class _FixedClock:
    def __init__(self, date: str):
        self._date = date
        self._tick = 0

    def factory(self):
        def now() -> str:
            self._tick += 1
            return f"{self._date}T{self._tick:02d}:00:00Z"

        return now


if __name__ == "__main__":
    unittest.main()
