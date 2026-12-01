<template>
  <section class="page" data-module="versioning">
    <header class="page-head">
      <div>
        <h2>模型参数版本化与迁移</h2>
        <p class="page-desc">
          存量文本参数迁移到带版本数据格式：原始输入与验证日期保留，无法解析的简写只记缺项不填默认值；
          评价报告按审定稿关联的原验证版本读取，新草稿只可领用已确认的可执行输入。
        </p>
      </div>
      <div class="page-actions">
        <button class="btn" type="button" data-testid="refresh" @click="reload">刷新证据</button>
      </div>
    </header>

    <p v-if="errorMessage" class="error-text" data-testid="error">{{ errorMessage }}</p>

    <article class="version-panel">
      <h3>① 已审定报告调阅（读取哪个版本）</h3>
      <div class="inline-form">
        <input v-model="reportId" data-testid="report-id" placeholder="报告编号，如 R-401" />
        <button class="btn primary" type="button" data-testid="open-report" @click="openReport">调阅报告</button>
      </div>
      <div v-if="reportEvidence" class="evidence-card" data-testid="report-evidence">
        <p><strong>{{ reportEvidence.report_id }}</strong>（{{ reportEvidence.report_status }}）实际读取版本：
          <span class="tag tag-version">{{ reportEvidence.reads_version }}</span>
          来源 <code>{{ reportEvidence.version_source }}</code> / 状态 <code>{{ reportEvidence.version_status }}</code>
        </p>
        <p>审定绑定哈希 <code>{{ reportEvidence.bound_content_hash }}</code>，
          当前版本哈希 <code>{{ reportEvidence.current_content_hash }}</code>，
          哈希核对：
          <span :class="reportEvidence.hash_intact ? 'tag tag-ok' : 'tag tag-bad'">
            {{ reportEvidence.hash_intact ? '一致' : '不一致' }}
          </span>
        </p>
        <p>场次当前版本为 <code>{{ reportEvidence.run_current_version_id }}</code>，
          报告是否跟随新版：
          <span :class="reportEvidence.uses_current_version ? 'tag tag-bad' : 'tag tag-ok'">
            {{ reportEvidence.uses_current_version ? '是（异常）' : '否，依据已冻结在审定版本' }}
          </span>
        </p>
        <p>保留的验证日期：{{ reportEvidence.verified_date_preserved }}；
          保留的原始输入：<code>{{ reportEvidence.raw_input_text_preserved.replace(/\n/g, ' / ') }}</code></p>
      </div>
    </article>

    <article class="version-panel">
      <h3>② 场次参数版本链（每次修订独立可回查）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead>
            <tr>
              <th>场次</th><th>验证日期</th><th>迁移状态</th><th>当前版本</th><th>版本链（来源 / 状态 / 缺项 / 可执行）</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="run in runs" :key="run.run_id" :data-testid="`run-${run.run_id}`">
              <td>{{ run.run_id }}<br /><small>{{ run.topic }}</small></td>
              <td>{{ run.verified_date }}</td>
              <td>{{ run.migration_state }}</td>
              <td><code>{{ run.current_version_id }}</code></td>
              <td>
                <div v-for="v in run.versions" :key="v.version_id" class="version-chip"
                     :data-testid="`version-${v.version_id}`">
                  <code>{{ v.version_id }}</code>
                  <span class="tag" :class="sourceClass(v.source)">{{ sourceLabel(v.source) }}</span>
                  <span class="tag" :class="v.status === 'confirmed' ? 'tag-ok' : v.status === 'rolled_back' ? 'tag-bad' : 'tag-warn'">
                    {{ statusLabel(v.status) }}
                  </span>
                  <span v-if="v.gap_count" class="tag tag-warn">缺项 {{ v.gap_count }}</span>
                  <span :class="v.executable ? 'tag tag-ok' : 'tag tag-bad'">
                    {{ v.executable ? '可执行' : '不可执行' }}
                  </span>
                  <button class="link" type="button" @click="showGaps(v.version_id)">查看缺项责任方</button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </article>

    <article class="version-panel">
      <h3>③ 存量迁移作业（中断 / 恢复 / 回滚）</h3>
      <div class="inline-form">
        <input v-model="jobId" data-testid="job-id" placeholder="作业编号，如 MIG-9" />
        <input v-model="jobRunIds" data-testid="job-runs" placeholder="场次编号，逗号分隔，如 Y7,Y8" />
        <input v-model="actor" data-testid="actor" placeholder="操作人" />
        <button class="btn primary" type="button" data-testid="start-migration" @click="startMigration">启动迁移</button>
        <button class="btn" type="button" data-testid="interrupt-migration" @click="interruptBatch">处理一批并中断</button>
        <button class="btn" type="button" data-testid="resume-migration" @click="resumeMigration">恢复迁移</button>
        <button class="btn ghost" type="button" data-testid="rollback-migration" @click="rollback">回滚作业</button>
      </div>
      <div v-if="jobView" class="evidence-card" data-testid="job-view">
        <p>作业 <code>{{ jobView.job_id }}</code> 状态：<strong>{{ jobView.status }}</strong>
          <span v-if="jobView.interrupted" class="tag tag-warn">停在检查点</span>
        </p>
        <p>已处理：{{ jobView.processed.join('、') || '—' }}；
          待处理：{{ jobView.pending.join('、') || '—' }}</p>
        <div v-if="jobView.remaining_gaps.length">
          <p>剩余缺项工作清单：</p>
          <ul v-for="group in jobView.remaining_gaps" :key="group.run_id">
            <li>
              <strong>{{ group.run_id }}</strong>
              <ul>
                <li v-for="(gap, idx) in group.worklist" :key="idx">
                  <span class="tag tag-warn">{{ gap.owner }}</span>
                  {{ gap.code }}：{{ gap.detail }}
                  <code v-if="gap.raw_line">（原文：{{ gap.raw_line }}）</code>
                </li>
              </ul>
            </li>
          </ul>
        </div>
      </div>
    </article>

    <article class="version-panel">
      <h3>④ 数据治理与新稿核验</h3>
      <div class="inline-form">
        <input v-model="shortToken" data-testid="short-token" placeholder="简写，如 cs" />
        <input v-model="shortKey" data-testid="short-key" placeholder="规范键，如 current_speed" />
        <button class="btn" type="button" data-testid="register-shorthand" @click="registerShorthand">补登简写</button>
        <input v-model="repairVersion" data-testid="repair-version" placeholder="待修复草稿版本，如 Y7-v2" />
        <button class="btn" type="button" data-testid="repair-draft" @click="repairDraft">按新词典重解析</button>
      </div>
      <div class="inline-form">
        <input v-model="draftRun" data-testid="draft-run" placeholder="新稿场次，如 Y9" />
        <input v-model="draftParams" data-testid="draft-params"
               placeholder='结构化参数 JSON，如 {"wind_speed":11.5,"water_temp":19.1,"salinity":33.6,"current_speed":0.72}' />
        <button class="btn primary" type="button" data-testid="submit-draft" @click="submitDraft">提交新稿（服务端核验）</button>
      </div>
      <div class="inline-form">
        <input v-model="confirmVersionId" data-testid="confirm-version" placeholder="待确认版本，如 Y7-v2" />
        <button class="btn primary" type="button" data-testid="confirm-version-btn" @click="confirmVersion">确认版本</button>
      </div>
      <div v-if="lastWorklist.length" class="evidence-card" data-testid="worklist">
        <p>服务端核验工作清单（谁需要处理缺项）：</p>
        <ul>
          <li v-for="(gap, idx) in lastWorklist" :key="idx">
            <span class="tag tag-warn">{{ gap.owner }}</span>
            {{ gap.code }}：{{ gap.detail }}
            <code v-if="gap.raw_line">（原文：{{ gap.raw_line }}）</code>
          </li>
        </ul>
      </div>
    </article>

    <article class="version-panel">
      <h3>⑤ 审计证据链（只追加）</h3>
      <div class="table-scroll">
        <table class="data-table">
          <thead><tr><th>#</th><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>明细</th></tr></thead>
          <tbody>
            <tr v-for="event in auditEvents" :key="event.seq" :data-testid="`audit-${event.seq}`">
              <td>{{ event.seq }}</td><td>{{ event.at }}</td><td>{{ event.actor }}</td>
              <td>{{ event.action }}</td><td>{{ event.target }}</td>
              <td><code>{{ JSON.stringify(event.detail) }}</code></td>
            </tr>
          </tbody>
        </table>
      </div>
    </article>
  </section>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'

import {
  versioningApi,
  type AuditEvent,
  type GapItem,
  type MigrationJob,
  type ReportEvidence,
  type RunItem,
} from '@/api/versioning'

const runs = ref<RunItem[]>([])
const auditEvents = ref<AuditEvent[]>([])
const reportEvidence = ref<ReportEvidence | null>(null)
const jobView = ref<MigrationJob | null>(null)
const lastWorklist = ref<GapItem[]>([])
const errorMessage = ref('')

const reportId = ref('R-401')
const jobId = ref('MIG-9')
const jobRunIds = ref('Y7,Y8')
const actor = ref('迁移执行器甲')
const shortToken = ref('cs')
const shortKey = ref('current_speed')
const repairVersion = ref('Y7-v2')
const draftRun = ref('Y9')
const draftParams = ref('{"wind_speed":11.5,"water_temp":19.1,"salinity":33.6,"current_speed":0.72}')
const confirmVersionId = ref('Y7-v2')

function sourceLabel(source: string): string {
  return { legacy: '存量快照', migration: '迁移稿', manual: '人工稿' }[source] ?? source
}
function sourceClass(source: string): string {
  return { legacy: 'tag-version', migration: 'tag-warn', manual: 'tag-ok' }[source] ?? 'tag-warn'
}
function statusLabel(status: string): string {
  return { confirmed: '已确认', draft: '草稿', rolled_back: '已回滚' }[status] ?? status
}

async function reload() {
  errorMessage.value = ''
  try {
    const [runData, auditData] = await Promise.all([
      versioningApi.listRuns(),
      versioningApi.listAudit(),
    ])
    runs.value = runData.items
    auditEvents.value = auditData.items
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '数据读取失败'
  }
}

async function openReport() {
  errorMessage.value = ''
  try {
    reportEvidence.value = await versioningApi.openReport(reportId.value.trim())
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '报告调阅失败'
  }
}

async function showGaps(versionId: string) {
  errorMessage.value = ''
  try {
    const detail = await versioningApi.getVersion(versionId)
    lastWorklist.value = (detail.gaps as GapItem[] | undefined) ?? []
    if (!lastWorklist.value.length) {
      errorMessage.value = `${versionId} 无缺项`
    }
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '缺项读取失败'
  }
}

async function startMigration() {
  errorMessage.value = ''
  try {
    const runIds = jobRunIds.value.split(',').map((s) => s.trim()).filter(Boolean)
    await versioningApi.startMigration(jobId.value.trim(), runIds, actor.value.trim())
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '迁移启动失败'
  }
}

async function interruptBatch() {
  errorMessage.value = ''
  try {
    const result = await versioningApi.processBatch(jobId.value.trim(), actor.value.trim(), 1)
    jobView.value = result.job
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '批处理失败'
  }
}

async function resumeMigration() {
  errorMessage.value = ''
  try {
    const result = await versioningApi.resumeMigration(jobId.value.trim(), actor.value.trim())
    jobView.value = result.job
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '恢复失败'
  }
}

async function rollback() {
  errorMessage.value = ''
  try {
    await versioningApi.rollbackMigration(jobId.value.trim(), actor.value.trim())
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '回滚失败'
  }
}

async function registerShorthand() {
  errorMessage.value = ''
  try {
    await versioningApi.registerShorthand(
      shortToken.value.trim(), shortKey.value.trim(), '数据治理岗')
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '简写补登失败'
  }
}

async function repairDraft() {
  errorMessage.value = ''
  try {
    await versioningApi.repairDraft(repairVersion.value.trim(), '数据治理岗')
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '草稿修复失败'
  }
}

async function submitDraft() {
  errorMessage.value = ''
  try {
    let parameters: Record<string, unknown> = {}
    try {
      parameters = JSON.parse(draftParams.value) as Record<string, unknown>
    } catch {
      throw new Error('结构化参数不是合法 JSON')
    }
    const result = await versioningApi.submitDraft(
      draftRun.value.trim(), parameters, '分析员乙')
    lastWorklist.value = result.worklist
    errorMessage.value = result.accepted ? '' : '新稿未通过服务端核验，见工作清单'
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '新稿提交失败'
  }
}

async function confirmVersion() {
  errorMessage.value = ''
  try {
    const result = await versioningApi.confirmVersion(confirmVersionId.value.trim(), '审定人')
    lastWorklist.value = result.worklist
    if (!result.confirmed) errorMessage.value = '版本仍含缺项，确认被拒，见工作清单'
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '版本确认失败'
  }
}

onMounted(reload)
</script>

<style scoped>
.version-panel {
  background: var(--card-bg, #fff);
  border: 1px solid var(--border-color, #d9e2ec);
  border-radius: 10px;
  padding: 16px 18px;
  margin-bottom: 18px;
}
.inline-form {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  align-items: center;
  margin-bottom: 10px;
}
.inline-form input {
  padding: 7px 10px;
  border: 1px solid var(--border-color, #cbd5e1);
  border-radius: 6px;
  min-width: 160px;
}
.evidence-card {
  background: #f8fafc;
  border-left: 4px solid #2563eb;
  border-radius: 6px;
  padding: 10px 14px;
  margin-top: 8px;
}
.version-chip {
  display: flex;
  flex-wrap: wrap;
  gap: 6px;
  align-items: center;
  padding: 4px 0;
}
.tag {
  display: inline-block;
  padding: 2px 8px;
  border-radius: 999px;
  font-size: 12px;
  background: #e2e8f0;
}
.tag-ok { background: #dcfce7; color: #166534; }
.tag-warn { background: #fef3c7; color: #92400e; }
.tag-bad { background: #fee2e2; color: #991b1b; }
.tag-version { background: #dbeafe; color: #1e40af; }
code {
  background: #f1f5f9;
  padding: 1px 5px;
  border-radius: 4px;
}
</style>
