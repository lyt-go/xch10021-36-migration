"""参数版本化子域的常量、状态与结构化字典约定。

版本化子域的全部聚合（场次、版本、迁移作业、报告绑定、审计、简写词典）
保存在 store 的同一个命名空间根文档里，使一次写事务能原子覆盖多个聚合。
"""
from __future__ import annotations

# ---- store 命名空间（不在 SEED_ROWS 内，由 bootstrap 幂等创建）----
NS_VERSIONING = "versioning"

# 根文档内的聚合键
DOC_RUNS = "runs"
DOC_VERSIONS = "versions"
DOC_MIGRATIONS = "migrations"
DOC_REPORT_BINDINGS = "report_bindings"
DOC_AUDIT = "audit"
DOC_SHORTHAND = "shorthand"

# ---- 参数版本来源 ----
SRC_LEGACY = "legacy"        # 存量文本参数的不可变快照
SRC_MIGRATION = "migration"  # 存量迁移产生的草稿
SRC_MANUAL = "manual"        # 人工新修订草稿

# ---- 参数版本状态 ----
ST_CONFIRMED = "confirmed"      # 已确认（legacy 快照或人工确认稿），不可再改、可回查
ST_DRAFT = "draft"              # 草稿，含缺项，禁止领用执行
ST_ROLLED_BACK = "rolled_back"  # 被回滚的迁移草稿，保留为历史证据

# ---- 迁移作业状态 ----
MIG_RUNNING = "running"      # 进行中（可能停在检查点上）
MIG_COMPLETED = "completed"  # 全部场次处理完毕（不代表没有缺项）
MIG_ROLLED_BACK = "rolled_back"

# ---- 缺项责任方（决定工作清单派给谁）----
OWNER_GOVERNANCE = "数据治理岗"  # 历史简写无法解析，迁移阶段产生
OWNER_SUBMITTER = "提交人"       # 人工新稿自带的缺项

# ---- 版本序号约定 ----
LEGACY_SEQ = 1  # 每个场次的 legacy 快照固定为 v1

# 新草稿至少应具备的结构化参数键，缺了即计入缺项。
REQUIRED_PARAM_KEYS = ["wind_speed", "water_temp", "salinity", "current_speed"]


def is_executable(version: dict) -> bool:
    """只有「已确认且无缺项」的版本才允许被新草稿/新运行领用。

    含缺项的 legacy 快照虽然是已确认的历史证据，但不可执行；
    未确认的迁移草稿同样不可执行。
    """
    return version.get("status") == ST_CONFIRMED and not version.get("gaps")
