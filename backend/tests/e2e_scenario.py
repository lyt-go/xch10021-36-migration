"""端到端场景脚本：对运行中的服务按业务叙述顺序验证。

运行（需先启动服务，默认 8011 端口）：
  cd backend && .venv/bin/python tests/e2e_scenario.py
"""
from __future__ import annotations

import json
import os
import urllib.request

BASE = os.environ.get("VERSIONING_BASE", "http://127.0.0.1:8011/api/versioning")
PASS = 0


def call(method: str, path: str, payload: dict | None = None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())


def check(label: str, condition: bool, detail: str = "") -> None:
    global PASS
    if condition:
        PASS += 1
    print(f"[{'PASS' if condition else 'FAIL'}] {label}" + (f" -> {detail}" if detail else ""))
    if not condition:
        raise AssertionError(label)


def heading(text: str) -> None:
    print("\n" + "=" * 68 + f"\n{text}\n" + "=" * 68)


# ---- 1. 存量快照：原始输入与验证日期保留，未知简写不被默认值顶替 ----
heading("1. 存量引导与不可变快照")
_, runs = call("GET", "/runs")
by_id = {r["run_id"]: r for r in runs["items"]}
check("三个存量场次就位", set(by_id) == {"Y7", "Y8", "Y9"})
check("Y7 原始手填文本逐字保留", "cs=0.8" in by_id["Y7"]["raw_input_text"])
check("Y7 验证日期保留", by_id["Y7"]["verified_date"] == "2026-08-10")

_, v1 = call("GET", "/versions/Y7-v1")
gap_lines = [g["raw_line"] for g in v1["gaps"] if g["code"] == "UNRESOLVED_SHORTHAND"]
check("Y7-v1 把未知简写 cs 记为缺项", gap_lines == ["cs=0.8"])
check("未知简写未被默认值顶替（无 current_speed）", "current_speed" not in v1["parameters"])
check("已知简写 ws 正常展开", v1["parameters"]["wind_speed"] == 12.5)
check("Y7-v1 是已确认历史证据但不可执行",
      v1["status"] == "confirmed" and not v1["executable"])

# ---- 2. 审查旧报告：看见读的是哪个版本 ----
heading("2. 再次调阅已审定历史报告 R-401")
_, report = call("GET", "/reports/R-401")
check("报告按审定依据读取 Y7-v1", report["reads_version"] == "Y7-v1")
check("读取版本来源为 legacy", report["version_source"] == "legacy")
check("绑定哈希与当前版本哈希一致", report["hash_intact"] is True)
check("报告内保留验证日期", report["verified_date_preserved"] == "2026-08-10")
check("报告内保留原始文本", "cs=0.8" in report["raw_input_text_preserved"])

# ---- 3. 存量迁移先中断：检查点落库 ----
heading("3. 存量迁移中断（MIG-1：Y7、Y8，处理 1 个后中断）")
call("POST", "/migrations",
     {"job_id": "MIG-1", "run_ids": ["Y7", "Y8"], "actor": "迁移执行器甲"})
_, batch1 = call("POST", "/migrations/MIG-1/batch",
                 {"actor": "迁移执行器甲", "fail_after": 1})
check("首批处理后返回中断标记", batch1["interrupted"] is True)
check("检查点已落库：已处理 Y7", batch1["job"]["processed"] == ["Y7"])
check("未处理 Y8 保留在待办", batch1["job"]["pending"] == ["Y8"])
_, y7_mig = call("GET", "/versions/Y7-v2")
check("中断点上 Y7 迁移草稿已生成且带缺项",
      y7_mig["status"] == "draft" and y7_mig["source"] == "migration"
      and y7_mig["gap_count"] >= 1)

# ---- 4. 中断期间另一人提交同场次新稿：看见谁处理缺项 ----
heading("4. 迁移未完成期间，分析员乙提交 Y7 新参数")
_, sub = call("POST", "/runs/Y7/drafts",
              {"actor": "分析员乙", "parameters": {"wind_speed": 13.0}})
check("新稿被服务端拒绝领用", sub["accepted"] is False)
owners = {w["owner"] for w in sub["worklist"]}
codes = {w["code"] for w in sub["worklist"]}
check("基线缺项派给数据治理岗", "数据治理岗" in owners)
check("新稿缺参数派给提交人", "提交人" in owners)
check("命中基线不可执行与缺参数两类规则",
      {"BASE_NOT_EXECUTABLE", "MISSING_REQUIRED"} <= codes)
check("被拒稿仍留痕为独立、不可执行草稿",
      sub["version"]["status"] == "draft" and not sub["version"]["executable"])

# ---- 5. 恢复迁移：剩余场次补处理，已处理不重复 ----
heading("5. 从检查点恢复迁移")
_, resumed = call("POST", "/migrations/MIG-1/resume", {"actor": "迁移执行器甲"})
check("恢复后作业完成", resumed["job"]["status"] == "completed")
check("恢复只补处理 Y8，不重复 Y7",
      resumed["job"]["processed"] == ["Y7", "Y8"])
_, y7_versions = call("GET", "/runs/Y7/versions")
ids = [v["version_id"] for v in y7_versions["items"]]
check("Y7 版本链：legacy + 迁移稿 + 人工稿各自独立可回查",
      ids == ["Y7-v1", "Y7-v2", "Y7-v3"])
mig_drafts = [v for v in y7_versions["items"] if v["source"] == "migration"]
check("Y7 迁移草稿只有一份（恢复未重复建版）", len(mig_drafts) == 1)

# ---- 6. 让一条历史项可解析、另一条保持未知 ----
heading("6. 简写补登与缺项修复（cs 可解析、「流速」仍未知）")
call("POST", "/shorthand",
     {"token": "cs", "canonical_key": "current_speed", "actor": "数据治理岗"})
_, rep_y7 = call("POST", "/versions/Y7-v2/repair", {"actor": "数据治理岗"})
check("Y7 修复后缺项清零", rep_y7["version"]["gap_count"] == 0)
call("POST", "/versions/Y8-v2/repair", {"actor": "数据治理岗"})
_, y8v2 = call("GET", "/versions/Y8-v2")
unknown = [g["raw_line"] for g in y8v2["gaps"] if g["code"] == "UNRESOLVED_SHORTHAND"]
check("Y8 仍有未知简写（未填默认值）", unknown == ["流速=0.6"])

_, reject = call("POST", "/versions/Y8-v2/confirm", {"actor": "审定人"})
check("含未知项的 Y8 确认被拒", reject["confirmed"] is False)
check("Y8 缺项责任方为数据治理岗",
      all(w["owner"] == "数据治理岗" for w in reject["worklist"]))
_, confirm = call("POST", "/versions/Y7-v2/confirm", {"actor": "审定人"})
check("无缺项的 Y7 迁移稿确认成功且可执行",
      confirm["confirmed"] is True and confirm["version"]["executable"] is True)

# ---- 7. 迁移确认后旧报告仍读原版本 ----
heading("7. 迁移确认后再次核对报告依据")
_, report2 = call("GET", "/reports/R-401")
check("报告依旧读取 Y7-v1 而非新版", report2["reads_version"] == "Y7-v1")
check("哈希证据仍然一致", report2["hash_intact"] is True)
check("报告版本已不是场次当前版本（依据被冻结）",
      report2["uses_current_version"] is False)
check("场次当前版本已推进到 Y7-v2", report2["run_current_version_id"] == "Y7-v2")

# ---- 8. 回滚：独立作业 MIG-2 作用于 Y9 ----
heading("8. 迁移回滚（MIG-2：Y9）")
call("POST", "/migrations",
     {"job_id": "MIG-2", "run_ids": ["Y9"], "actor": "迁移执行器甲"})
call("POST", "/migrations/MIG-2/batch", {"actor": "迁移执行器甲"})
_, y9v2 = call("GET", "/versions/Y9-v2")
check("回滚前 Y9 迁移草稿存在", y9v2["status"] == "draft")
_, rb = call("POST", "/migrations/MIG-2/rollback", {"actor": "迁移执行器甲"})
check("回滚标记 Y9-v2", rb["rollback"]["rolled_back_versions"] == ["Y9-v2"])
_, y9v2_after = call("GET", "/versions/Y9-v2")
check("Y9-v2 状态变为 rolled_back（证据保留不删除）",
      y9v2_after["status"] == "rolled_back")
_, runs_after = call("GET", "/runs")
y9_after = next(r for r in runs_after["items"] if r["run_id"] == "Y9")
check("Y9 当前版本回到 legacy Y9-v1", y9_after["current_version_id"] == "Y9-v1")
_, report3 = call("GET", "/reports/R-401")
check("回滚不影响已审定报告依据",
      report3["reads_version"] == "Y7-v1" and report3["hash_intact"])

# ---- 9. 审计证据链与通用模块无回归 ----
heading("9. 审计证据链与通用模块回归")
_, audit = call("GET", "/audit")
actions = [e["action"] for e in audit["items"]]
for required in ["LEGACY_SNAPSHOT", "REPORT_FINALIZE", "MIGRATION_INTERRUPT",
                 "MIGRATION_RESUME", "MIGRATION_ROLLBACK", "VERSION_CONFIRM",
                 "CONFIRM_REJECT", "DRAFT_SUBMIT"]:
    check(f"审计含 {required}", required in actions)
seqs = [e["seq"] for e in audit["items"]]
check("审计事件严格递增只追加", seqs == list(range(1, len(seqs) + 1)))

with urllib.request.urlopen(BASE.replace("/api/versioning", "/api/model_simulation?size=1")) as r:
    generic = json.loads(r.read().decode())
check("通用模型模拟模块接口无回归", generic["total"] >= 1)

print("\n" + "#" * 68 + f"\n端到端场景全部通过：{PASS} 项断言\n" + "#" * 68)
