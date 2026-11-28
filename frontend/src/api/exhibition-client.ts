/** 跨模块会展引擎 API：执行历史、配额视图、进度推进等。 */
import { request } from './client'
import type { ExhibitionHistory, QuotaSummary, DAGStatus, HandoverResult } from '@/data/exhibition-types'

const EXHIBITION_BASE = '/api/exhibition'

export async function fetchBoothHistory(boothNo: string): Promise<ExhibitionHistory> {
  const response = await request(`${EXHIBITION_BASE}/${boothNo}/history`)
  if (!response.ok) throw new Error('执行历史查询失败')
  return await response.json()
}

export async function advanceConstructionNode(nodeId: number): Promise<{ ok: boolean; reason: string }> {
  const response = await request(`${EXHIBITION_BASE}/advance/${nodeId}`, { method: 'POST' })
  return await response.json()
}

export async function fetchQuotaSummary(): Promise<QuotaSummary> {
  const response = await request(`${EXHIBITION_BASE}/quota`)
  if (!response.ok) throw new Error('配额数据读取失败')
  return await response.json()
}

export async function signoffChecklist(checklistId: number): Promise<{ ok: boolean; reason: string }> {
  const response = await request(`${EXHIBITION_BASE}/checklist/${checklistId}/signoff`, { method: 'POST' })
  return await response.json()
}

export async function confirmHandover(handoverId: number): Promise<HandoverResult> {
  const response = await request(`${EXHIBITION_BASE}/handover/${handoverId}/confirm`, { method: 'POST' })
  return await response.json()
}

export async function issueChangeOrder(changeId: number): Promise<{ ok: boolean; reason: string }> {
  const response = await request(`${EXHIBITION_BASE}/change/${changeId}/issue`, { method: 'POST' })
  return await response.json()
}

export async function fetchSafetyStatus(boothNo: string): Promise<{ ok: boolean; reason: string }> {
  const response = await request(`${EXHIBITION_BASE}/safety/${boothNo}`)
  return await response.json()
}

export async function fetchDAGStatus(): Promise<DAGStatus> {
  const response = await request(`${EXHIBITION_BASE}/dag/validate`)
  return await response.json()
}

export async function fetchScheduleConflicts(): Promise<{ conflicts: Record<string, unknown>[]; count: number }> {
  const response = await request(`${EXHIBITION_BASE}/conflicts`)
  return await response.json()
}

/** 参展商-展位关联查验结论（登记与查询共用同一套备注解释）。 */
export async function fetchExhibitorAssociation(exhibitorId: number): Promise<Record<string, unknown>> {
  const response = await request(`${EXHIBITION_BASE}/exhibitor/${exhibitorId}/association`)
  if (!response.ok) throw new Error('展位关联查询失败')
  return await response.json()
}

/** 值班员签发施工签到许可。 */
export async function issueCheckinPermit(payload: {
  exhibitor_id: number
  verification_no?: string
  booth_no?: string
  officer?: string
  reason?: string
}): Promise<Record<string, unknown>> {
  const response = await request(`${EXHIBITION_BASE}/checkin/permits`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return await response.json()
}

/** 旧单入口和新展位入口共用：同一查验号最多确认一笔。 */
export async function confirmCheckin(
  verificationNo: string,
  boothNo?: string,
  entry = '签到入口',
): Promise<Record<string, unknown>> {
  const response = await request(`${EXHIBITION_BASE}/checkin/${encodeURIComponent(verificationNo)}/confirm`, {
    method: 'POST',
    body: JSON.stringify({ booth_no: boothNo, entry }),
  })
  return await response.json()
}

/** 实际签到回执：能进哪个展位、何时能再次办理。 */
export async function fetchCheckinReceipt(verificationNo: string): Promise<Record<string, unknown>> {
  const response = await request(`${EXHIBITION_BASE}/checkin/${encodeURIComponent(verificationNo)}/receipt`)
  if (!response.ok) throw new Error('签到回执读取失败')
  return await response.json()
}

/** 提交换位（受理中不影响原归属）。 */
export async function requestBoothTransfer(payload: {
  exhibitor_id: number
  new_booth_no: string
  verification_no?: string
}): Promise<Record<string, unknown>> {
  const response = await request(`${EXHIBITION_BASE}/checkin/transfers`, {
    method: 'POST',
    body: JSON.stringify(payload),
  })
  return await response.json()
}