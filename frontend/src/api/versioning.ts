/** 参数版本化子域接口封装：版本、迁移、缺项工作清单与报告依据。 */
import { request } from './client'

async function send<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await request(path, init)
  if (!response.ok) {
    let detail = `接口返回 ${response.status}`
    try {
      detail = (await response.json()).detail ?? detail
    } catch {
      /* 保留默认提示 */
    }
    throw new Error(detail)
  }
  return (await response.json()) as T
}

export type VersionBrief = {
  version_id: string
  seq: number
  source: string
  status: string
  executable: boolean
  gap_count: number
  base_version_id: string | null
  created_by: string
  created_at: string
  content_hash: string
}

export type GapItem = {
  owner: string
  code: string
  line_no: number | null
  raw_line: string | null
  detail: string
  target_version?: string
}

export type RunItem = {
  run_id: string
  topic: string
  verified_date: string
  migration_state: string
  current_version_id: string
  raw_input_text: string
  versions: VersionBrief[]
}

export type ReportEvidence = {
  report_id: string
  report_status: string
  reads_version: string
  version_source: string
  version_status: string
  bound_content_hash: string
  current_content_hash: string
  hash_intact: boolean
  run_current_version_id: string
  uses_current_version: boolean
  verified_date_preserved: string
  raw_input_text_preserved: string
  finalized_at: string
  finalized_by: string
  version_detail: VersionBrief
}

export type AuditEvent = {
  seq: number
  at: string
  actor: string
  action: string
  target: string
  detail: Record<string, unknown>
}

export type MigrationJob = {
  job_id: string
  status: string
  interrupted: boolean
  processed: string[]
  pending: string[]
  remaining_gaps: { run_id: string; worklist: GapItem[] }[]
  [key: string]: unknown
}

export type BatchResult = {
  ok: boolean
  interrupted: boolean
  message?: string
  job: MigrationJob
}

const base = '/api/versioning'

export const versioningApi = {
  listRuns: () => send<{ items: RunItem[] }>(`${base}/runs`),
  listVersions: (runId: string) =>
    send<{ items: VersionBrief[] }>(`${base}/runs/${runId}/versions`),
  getVersion: (versionId: string) => send<VersionBrief & Record<string, unknown>>(`${base}/versions/${versionId}`),
  startMigration: (jobId: string, runIds: string[], actor: string) =>
    send<{ ok: boolean }>(`${base}/migrations`, {
      method: 'POST',
      body: JSON.stringify({ job_id: jobId, run_ids: runIds, actor }),
    }),
  processBatch: (jobId: string, actor: string, failAfter?: number) =>
    send<BatchResult>(`${base}/migrations/${jobId}/batch`, {
      method: 'POST',
      body: JSON.stringify({ actor, fail_after: failAfter ?? null }),
    }),
  resumeMigration: (jobId: string, actor: string) =>
    send<BatchResult>(`${base}/migrations/${jobId}/resume`, {
      method: 'POST',
      body: JSON.stringify({ actor }),
    }),
  rollbackMigration: (jobId: string, actor: string) =>
    send<{ ok: boolean; rollback: Record<string, unknown> }>(
      `${base}/migrations/${jobId}/rollback`,
      { method: 'POST', body: JSON.stringify({ actor }) },
    ),
  getMigration: (jobId: string) =>
    send<{ job: MigrationJob }>(`${base}/migrations/${jobId}`),
  registerShorthand: (token: string, canonicalKey: string, actor: string) =>
    send(`${base}/shorthand`, {
      method: 'POST',
      body: JSON.stringify({ token, canonical_key: canonicalKey, actor }),
    }),
  repairDraft: (versionId: string, actor: string) =>
    send(`${base}/versions/${versionId}/repair`, {
      method: 'POST',
      body: JSON.stringify({ actor }),
    }),
  submitDraft: (runId: string, parameters: Record<string, unknown>, actor: string) =>
    send<{ accepted: boolean; version: VersionBrief; worklist: GapItem[] }>(
      `${base}/runs/${runId}/drafts`,
      { method: 'POST', body: JSON.stringify({ parameters, actor }) },
    ),
  confirmVersion: (versionId: string, actor: string) =>
    send<{ confirmed: boolean; version: VersionBrief; worklist: GapItem[] }>(
      `${base}/versions/${versionId}/confirm`,
      { method: 'POST', body: JSON.stringify({ actor }) },
    ),
  openReport: (reportId: string) =>
    send<ReportEvidence>(`${base}/reports/${reportId}`),
  listAudit: () => send<{ items: AuditEvent[] }>(`${base}/audit`),
}
