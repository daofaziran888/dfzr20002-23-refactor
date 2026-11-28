<template>
  <section class="page">
    <header class="page-head">
      <div>
        <h2>展位执行链</h2>
        <p class="page-desc">输入展位编号（如 BOOT-A01）查看从规划到交场的完整执行历史</p>
      </div>
    </header>

    <form class="filter-bar" @submit.prevent="queryHistory">
      <label class="filter-item">
        <span>展位编号</span>
        <input
          v-model="boothNo"
          placeholder="输入展位编号，如 BOOT-A01"
          data-testid="booth-input"
        />
      </label>
      <button class="btn primary" data-testid="query-history" type="submit">查询执行历史</button>
    </form>

    <p v-if="errorMessage" class="error-text">{{ errorMessage }}</p>

    <section class="info-card checkin-card" data-testid="checkin-panel">
      <h4>施工签到 / 换位</h4>
      <p class="page-desc">
        值班员签发的签到许可与换位后的新展位签到共用同一个查验号，同一查验号最多确认一笔。
      </p>
      <form class="filter-bar" @submit.prevent="issuePermit">
        <label class="filter-item">
          <span>参展商编号</span>
          <input v-model="exhibitorId" data-testid="checkin-exhibitor" placeholder="如 1" />
        </label>
        <label class="filter-item">
          <span>查验号</span>
          <input v-model="verificationNo" data-testid="checkin-verification" placeholder="如 CHK-EXH1-BOOT-A01" />
        </label>
        <label class="filter-item">
          <span>办理展位</span>
          <input v-model="checkinBoothNo" data-testid="checkin-booth" placeholder="如 BOOT-A01" />
        </label>
        <button class="btn" data-testid="checkin-issue" type="submit">签发许可</button>
        <button class="btn" data-testid="checkin-confirm-old" type="button" @click="confirmAt('旧单')">确认旧单</button>
        <button class="btn" data-testid="checkin-confirm-new" type="button" @click="confirmAt('新展位')">确认新展位</button>
        <button class="btn" data-testid="checkin-receipt" type="button" @click="loadReceipt">查看回执</button>
        <button class="btn ghost" data-testid="checkin-transfer" type="button" @click="submitTransfer">提交换位</button>
      </form>
      <p v-if="checkinMessage" data-testid="checkin-message" class="checkin-message">{{ checkinMessage }}</p>
      <dl v-if="receipt" class="receipt" data-testid="checkin-receipt-view">
        <div>
          <dt>实际可进入展位</dt>
          <dd>{{ receipt.access_booth_no ?? '尚未确认' }}</dd>
        </div>
        <div>
          <dt>原归属展位</dt>
          <dd>{{ receipt.original_booth_no ?? '—' }}</dd>
        </div>
        <div>
          <dt>已确认笔数</dt>
          <dd>{{ receipt.confirmed_count ?? 0 }}</dd>
        </div>
        <div>
          <dt>可再次办理时间</dt>
          <dd>{{ receipt.next_checkin_at ? formatTime(Date.parse(String(receipt.next_checkin_at)) / 1000) : '—' }}</dd>
        </div>
        <div>
          <dt>换位受理中</dt>
          <dd>{{ receipt.transfer_pending ? '是（新展位尚未生效）' : '否' }}</dd>
        </div>
      </dl>
    </section>

    <div v-if="history" class="history-view">
      <h3>展位：{{ history.booth_no }}</h3>

      <!-- 基本信息 -->
      <section class="info-card">
        <h4>基本信息</h4>
        <dl v-if="history.booth">
          <div v-for="(value, key) in basicInfo" :key="key">
            <dt>{{ key }}</dt>
            <dd>{{ value }}</dd>
          </div>
        </dl>
      </section>

      <!-- 原归属（换位后仍可查） -->
      <section v-if="history.booth?.['原展位编号']" class="info-card" data-testid="original-booth">
        <h4>原归属</h4>
        <p>原展位编号：{{ history.booth['原展位编号'] }}</p>
        <p v-if="history.booth['换位生效时刻']">换位生效：{{ history.booth['换位生效时刻'] }}</p>
      </section>

      <!-- 设计方案 -->
      <section v-if="history.design" class="info-card">
        <h4>设计方案</h4>
        <p>设计风格：{{ history.design['设计风格'] }} | 用电负荷：{{ history.design['用电负荷'] }}kW</p>
      </section>

      <!-- 安全巡检 -->
      <section class="info-card">
        <h4>安全巡检状态</h4>
        <p :class="history.current_safety.ok ? 'text-success' : 'text-danger'">
          {{ history.current_safety.ok ? '全部通过' : '存在未通过项' }}
        </p>
        <p v-if="!history.current_safety.ok">
          未通过巡检 {{ history.current_safety.failed_inspections?.length || 0 }} 条
        </p>
      </section>

      <!-- 用电配额 -->
      <section class="info-card">
        <h4>用电配额</h4>
        <p v-if="history.current_electrical?.quota">
          设计负荷 {{ history.current_electrical.quota.design_load }}kW
          | 回路总功率 {{ history.current_electrical.quota.total_circuit_power }}kW
          <span v-if="history.current_electrical.quota.over_draw > 0" class="text-danger">
            （超载 {{ history.current_electrical.quota.over_draw }}kW）
          </span>
        </p>
      </section>

      <!-- 排期冲突 -->
      <section v-if="history.schedule_conflicts?.length" class="info-card">
        <h4>排期冲突</h4>
        <ul>
          <li v-for="(conflict, idx) in history.schedule_conflicts" :key="idx">
            {{ (conflict as Record<string, string>).conflict }}
          </li>
        </ul>
      </section>

      <!-- 执行事件时间线 -->
      <section class="info-card">
        <h4>执行事件（{{ history.event_count }} 条）</h4>
        <div v-if="history.events?.length" class="event-timeline">
          <article
            v-for="event in history.events"
            :key="event.id"
            class="event-item"
          >
            <span class="event-time">{{ formatTime(event.timestamp) }}</span>
            <span class="event-module">[{{ event.module }}]</span>
            <strong class="event-action">{{ event.action }}</strong>
            <span v-if="event.extra?.booth_no" class="event-detail">
              → {{ event.extra.booth_no }}
            </span>
            <span v-if="event.extra?.node_name" class="event-detail">
              {{ event.extra.node_name }}
            </span>
          </article>
        </div>
        <p v-else class="empty-state">暂无执行事件记录</p>
      </section>
    </div>
  </section>
</template>

<script setup lang="ts">
import { ref, computed } from 'vue'
import {
  confirmCheckin,
  fetchBoothHistory,
  fetchCheckinReceipt,
  issueChangeOrder,
  issueCheckinPermit,
  requestBoothTransfer,
  signoffChecklist,
  confirmHandover,
} from '@/api/exhibition-client'
import type { ExhibitionHistory } from '@/data/exhibition-types'

const boothNo = ref('BOOT-A01')
const history = ref<ExhibitionHistory | null>(null)
const errorMessage = ref('')

const exhibitorId = ref('1')
const verificationNo = ref('CHK-EXH1-BOOT-A01')
const checkinBoothNo = ref('BOOT-A01')
const checkinMessage = ref('')
const receipt = ref<Record<string, unknown> | null>(null)

function describe(payload: Record<string, unknown>): string {
  if (payload.ok === false || typeof payload.detail === 'string') {
    return String(payload.detail ?? payload.reason ?? '操作未完成')
  }
  return String(payload.reason ?? '操作已完成')
}

async function issuePermit() {
  checkinMessage.value = ''
  try {
    const result = await issueCheckinPermit({
      exhibitor_id: Number(exhibitorId.value),
      verification_no: verificationNo.value || undefined,
      booth_no: checkinBoothNo.value || undefined,
    })
    checkinMessage.value = describe(result)
  } catch (error) {
    checkinMessage.value = error instanceof Error ? error.message : '签发失败'
  }
}

async function confirmAt(entry: '旧单' | '新展位') {
  checkinMessage.value = ''
  try {
    const result = await confirmCheckin(verificationNo.value, checkinBoothNo.value, entry)
    checkinMessage.value = describe(result)
    receipt.value = result
  } catch (error) {
    checkinMessage.value = error instanceof Error ? error.message : '确认失败'
  }
}

async function loadReceipt() {
  checkinMessage.value = ''
  try {
    receipt.value = await fetchCheckinReceipt(verificationNo.value)
    checkinMessage.value = describe(receipt.value)
  } catch (error) {
    receipt.value = null
    checkinMessage.value = error instanceof Error ? error.message : '回执读取失败'
  }
}

async function submitTransfer() {
  checkinMessage.value = ''
  try {
    const result = await requestBoothTransfer({
      exhibitor_id: Number(exhibitorId.value),
      new_booth_no: checkinBoothNo.value,
      verification_no: verificationNo.value || undefined,
    })
    checkinMessage.value = describe(result)
  } catch (error) {
    checkinMessage.value = error instanceof Error ? error.message : '换位提交失败'
  }
}

const basicInfo = computed(() => {
  const booth = history.value?.booth
  if (!booth) return {}
  const info: Record<string, unknown> = {}
  const showFields = ['展位编号', '面积尺寸', '开口方向', '所属区域', '登记编号', '负责人', 'status']
  for (const f of showFields) {
    if (booth[f as string] !== undefined) info[f] = booth[f as string]
  }
  return info
})

function formatTime(ts: number): string {
  const d = new Date(ts * 1000)
  return d.toLocaleString('zh-CN', { hour12: false })
}

async function queryHistory() {
  errorMessage.value = ''
  try {
    history.value = null
    const result = await fetchBoothHistory(boothNo.value)
    history.value = result
  } catch (e) {
    errorMessage.value = e instanceof Error ? e.message : '查询失败'
  }
}
</script>

<style scoped>
.history-view { margin-top: 24px; }
.info-card {
  background: #f8f9fa;
  border-radius: 8px;
  padding: 16px;
  margin-bottom: 16px;
}
.info-card h4 { margin: 0 0 8px; color: #333; }
.info-card dl { margin: 0; }
.info-card dt { font-size: 12px; color: #999; }
.info-card dd { margin: 0 0 4px 0; font-size: 14px; }
.event-timeline { display: flex; flex-direction: column; gap: 8px; }
.event-item {
  display: flex; gap: 12px; align-items: center;
  padding: 8px; background: #fff; border-radius: 4px;
  font-size: 13px;
}
.event-time { color: #999; font-size: 12px; min-width: 140px; }
.event-module { color: #666; font-size: 12px; }
.event-action { color: #1890ff; }
.event-detail { color: #52c41a; }
.text-success { color: #52c41a; }
.checkin-card .filter-bar { margin-bottom: 8px; }
.checkin-message { font-size: 13px; color: #1890ff; margin: 4px 0 8px; }
.receipt { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 8px; margin: 0; }
.receipt dt { font-size: 12px; color: #999; }
.receipt dd { margin: 0; font-size: 14px; color: #1f2937; }
.text-danger { color: #f5222d; }
</style>