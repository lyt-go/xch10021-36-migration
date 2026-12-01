# 海洋环境监测数据分析系统

海洋学家、监测工程师和数据分析师共同管理海洋监测站点，记录水质与生物多样性数据，分析生态环境变化趋势后按监测周期编制评估报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 站点登记 | `station_register` | 监测站点 | 站点编号、站点名称、所属海域 |
| 水质监测 | `water_quality` | 水质数据 | 监测站点、水温读数、盐度读数 |
| 浮游生物调查 | `plankton_survey` | 浮游生物记录 | 调查站点、网具型号、采样深度 |
| 底栖生物调查 | `benthos_survey` | 底栖生物记录 | 调查站点、底质类型、采样工具 |
| 沉积物分析 | `sediment_analysis` | 沉积物样品 | 采样站点、采样深度、粒度组成 |
| 营养盐监测 | `nutrient_monitor` | 营养盐数据 | 监测站点、硝酸盐浓度、磷酸盐浓度 |
| 赤潮预警 | `red_tide_alert` | 赤潮记录 | 发生海域、优势藻种、藻密度 |
| 海气观测 | `meteorological_obs` | 气象数据 | 观测站点、风速读数、风向数据 |
| 海流测量 | `current_measure` | 海流数据 | 测量站点、流速数据、流向数据 |
| 生物多样性评估 | `biodiversity_index` | 评估记录 | 评估区域、Shannon指数、Simpson指数 |
| 污染源排查 | `pollution_source` | 排查记录 | 排查区域、污染类型、疑似来源 |
| 栖息地制图 | `habitat_map` | 栖息地图层 | 图层名称、覆盖海域、底质类型 |
| 设备部署 | `equipment_deploy` | 设备记录 | 设备编号、设备类型、部署站点 |
| 数据校准 | `data_calibration` | 校准记录 | 仪器编号、校准项目、标准值 |
| 调查航次 | `research_voyage` | 航次档案 | 航次编号、调查海域、起止日期 |
| 模型模拟 | `model_simulation` | 模拟记录 | 模拟主题、模型类型、输入参数 |
| 评价报告 | `assessment_report` | 报告档案 | 报告标题、监测周期、评价海域 |
| 协作单位 | `cooperation_unit` | 协作档案 | 单位名称、协作内容、协作周期 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 模型参数版本化与存量迁移（`app/versioning`）

模型模拟的存量文本输入参数迁移到带版本的数据格式，并把评价报告的审定依据
固定到具体参数版本。它是独立于 18 个通用模块的子域，使用单独的 store 命名空间
`versioning`（单一根文档，一次事务原子覆盖场次、版本、迁移作业、报告绑定、
审计、简写词典），不改变任何通用模块行为。

核心不变量：

- **原始证据保留**：已验证场次的原始输入文本与验证日期逐字保留在不可变的
  `legacy` 快照（每场 `v1`）里，解析结果永不回写覆盖原文。
- **缺项不填默认值**：无法解析的历史简写只生成带责任方的缺项（`UNRESOLVED_SHORTHAND`），
  绝不用默认值顶替；含缺项的版本 `executable=false`，不能参与运行。
- **每次修订独立成版**：迁移稿、人工稿各自产生可回查版本（`Y7-v2`、`Y7-v3`…），
  带 `base_version_id` 与 `content_hash` 指纹；版本只追加、不删除，回滚只置
  `rolled_back` 状态并保留证据。
- **迁移可中断/恢复/回滚**：按场次分批、单场次单事务提交检查点；中断后
  `resume` 只处理剩余场次且不重复建版；回滚把场次当前版本退回 legacy，
  已审定报告依据不变。
- **服务端核验新草稿**：只允许领用「已确认且无缺项」的可执行基线；基线缺项
  派给数据治理岗（`BASE_NOT_EXECUTABLE`），新稿自身缺参数派给提交人
  （`MISSING_REQUIRED`），过期基线报 `STALE_BASE`。
- **报告按审定版本读取**：审定时固化 `bound_version_id` 与内容哈希，之后无论
  参数怎么修订或回滚，再次调阅都读原版本并核对哈希（`hash_intact`）。

### 接口（前缀 `/api/versioning`）

- `GET /runs`、`GET /runs/{run_id}/versions`、`GET /versions/{version_id}`
- `POST /migrations`、`POST /migrations/{job_id}/batch|resume|rollback`、`GET /migrations/{job_id}`
- `POST /shorthand`、`POST /versions/{id}/repair`、`POST /versions/{id}/confirm`
- `POST /runs/{run_id}/drafts`、`POST /reports`、`GET /reports/{report_id}`、`GET /audit`

前端在侧边栏「参数版本化」（路由 `/versioning`）提供版本链、缺项责任方、
迁移中断/恢复/回滚、报告读取证据与审计链的可视化。

### 验证

```bash
cd backend
.venv/bin/python -m unittest discover -s tests -v        # 11 个领域单元测试
# 端到端（先起服务，可用 VERSIONING_BASE 改地址）：
WORKBENCH_DB=/tmp/vdemo/demo.sqlite3 .venv/bin/uvicorn app.main:app --port 8011 &
.venv/bin/python tests/e2e_scenario.py                   # 49 项 HTTP 场景断言
```
