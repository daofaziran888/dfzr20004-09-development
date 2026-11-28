<template>
  <section class="page" :data-module="meta.key">
    <header class="page-head">
      <div>
        <h2>{{ meta.name }}</h2>
        <p class="page-desc">{{ meta.desc }}</p>
      </div>
      <div class="page-actions">
        <button class="btn primary" data-testid="open-create" type="button" @click="openCreate">
          登记{{ meta.entity }}
        </button>
        <button class="btn" data-testid="export" type="button" @click="exportRows">
          导出{{ meta.name }}清单
        </button>
      </div>
    </header>

    <div class="stat-row">
      <article v-for="item in stats" :key="item.label" class="stat-card">
        <span class="stat-label">{{ item.label }}</span>
        <strong class="stat-value">{{ item.value }}</strong>
      </article>
    </div>

    <p class="status-legend">
      <span v-for="item in statusSummary" :key="item.status" class="legend-item">
        {{ item.status }}：{{ item.count }}
      </span>
    </p>

    <form class="filter-bar" @submit.prevent="reload">
      <label v-for="field in filterFields" :key="field" class="filter-item">
        <span>{{ field }}</span>
        <input v-model="filters[field]" :data-testid="`filter-${field}`" :placeholder="`按${field}检索`" />
      </label>
      <button class="btn" data-testid="query" type="submit">查询</button>
      <button class="btn ghost" data-testid="reset" type="button" @click="resetFilters">重置条件</button>
    </form>

    <table class="data-table">
      <thead>
        <tr>
          <th v-for="column in meta.fields" :key="column">{{ column }}</th>
          <th>当前状态</th>
          <th>可执行动作</th>
        </tr>
      </thead>
      <tbody>
        <tr
          v-for="row in rows"
          :key="String(row.id)"
          :data-testid="`row-${row.id}`"
          :data-status="String(row.status)"
          :class="{ 'row-active': activeRow && activeRow.id === row.id }"
          @click="inspect(row)"
        >
          <td v-for="column in meta.fields" :key="column">{{ row[column] ?? '—' }}</td>
          <td>{{ row.status }}</td>
          <td class="row-actions">
            <button
              v-for="action in meta.actions"
              :key="action"
              class="link"
              type="button"
              :data-testid="`action-${row.id}-${action}`"
              @click.stop="runAction(action, row)"
            >
              {{ action }}
            </button>
          </td>
        </tr>
        <tr v-if="!rows.length">
          <td :colspan="meta.fields.length + 2" class="empty-state">
            暂无{{ meta.name }}数据，可先登记{{ meta.entity }}
          </td>
        </tr>
      </tbody>
    </table>

    <!-- 缺测 / 回执 / 发航复核的研判面板 -->
    <section v-if="activeRow" class="inspect-panel" data-testid="inspect-panel">
      <header class="inspect-head">
        <div>
          <h3>
            研判：{{ meta.entity }} #{{ activeRow.id }}
            <span class="badge" :data-state="String(activeRow.status)">{{ activeRow.status }}</span>
          </h3>
          <p class="page-desc">{{ inspectHint }}</p>
        </div>
        <button class="btn ghost" type="button" data-testid="close-inspect" @click="closeInspect">收起</button>
      </header>

      <p v-if="inspectError" class="error-text" data-testid="inspect-error">{{ inspectError }}</p>

      <!-- 缺测研判 -->
      <template v-if="evaluation">
        <div class="inspect-grid">
          <article class="inspect-card">
            <span class="stat-label">缺测窗口</span>
            <strong>{{ evaluation.window.start }} → {{ evaluation.window.end }}（{{ evaluation.window.minutes }} 分钟）</strong>
            <p class="hint">{{ evaluation.data_state_note }}</p>
          </article>
          <article class="inspect-card">
            <span class="stat-label">实际覆盖分钟</span>
            <strong data-testid="coverage-minutes">{{ evaluation.coverage_minutes }}</strong>
            <p class="hint">多条回执重叠只计一次（来源合计 {{ evaluation.raw_source_minutes }} 分钟）</p>
          </article>
          <article class="inspect-card">
            <span class="stat-label">未覆盖分钟</span>
            <strong data-testid="uncovered-minutes">{{ evaluation.uncovered_minutes }}</strong>
            <p class="hint">没有观测的分钟不按零读数放行</p>
          </article>
          <article class="inspect-card">
            <span class="stat-label">当前结论</span>
            <strong data-testid="conclusion">{{ evaluation.conclusion_label }}</strong>
            <p class="hint">迟到超警戒 {{ evaluation.late_warning_count }} 条</p>
          </article>
        </div>

        <h4>替代观测回执</h4>
        <table class="data-table" data-testid="receipt-table">
          <thead>
            <tr><th>回执</th><th>替代站</th><th>回执状态</th><th>回执窗口</th><th>实际覆盖</th><th>计入覆盖</th></tr>
          </thead>
          <tbody>
            <tr
              v-for="item in evaluation.receipts"
              :key="String(item.receipt_id)"
              :data-testid="`receipt-${item.receipt_id}`"
            >
              <td>#{{ item.receipt_id }}</td>
              <td data-testid="receipt-station">{{ item.替代站点 }}</td>
              <td>{{ item.receipt_status }}</td>
              <td>{{ item.window.start }} → {{ item.window.end }}</td>
              <td data-testid="receipt-covered">
                {{ item.actual_covered ? `${item.actual_covered.start} → ${item.actual_covered.end}（${item.actual_minutes} 分钟）` : '无交集' }}
              </td>
              <td>{{ item.counts_as_coverage ? '是' : '否' }}</td>
            </tr>
            <tr v-if="!evaluation.receipts.length">
              <td colspan="6" class="empty-state">尚无替代观测回执，缺测分钟全部待核</td>
            </tr>
          </tbody>
        </table>

        <h4>逐分钟段落</h4>
        <ul class="segment-list" data-testid="segments">
          <li
            v-for="segment in evaluation.segments"
            :key="`${segment.start}-${segment.end}-${segment.state}`"
            class="segment"
            :data-passable="String(segment.passable)"
          >
            <span class="segment-time">{{ segment.start }} → {{ segment.end }}</span>
            <span class="segment-state" :data-passable="String(segment.passable)">
              {{ segment.passable ? '可通行' : '尚不能认作可通行' }}
            </span>
            <span v-if="segment.reasons.length" class="segment-reason">{{ segment.reasons.join('；') }}</span>
          </li>
        </ul>

        <h4>迟到的原站超警戒记录</h4>
        <ul class="evidence-list" data-testid="late-warnings">
          <li v-for="item in evaluation.late_warnings" :key="String(item.reading_id)" data-testid="late-warning">
            {{ item.观测时间 }} {{ item.监测站点 }} {{ item.当前水位 }}（水位记录 #{{ item.reading_id }}）
          </li>
          <li v-if="!evaluation.late_warnings.length" class="empty-state">暂无迟到超警戒记录</li>
        </ul>

        <p class="next-check" data-testid="next-check">
          下一次复测：
          <RouterLink :to="evaluation.next_check.path" data-testid="next-check-link">
            {{ evaluation.next_check.text }}
          </RouterLink>
        </p>
      </template>

      <!-- 回执自身覆盖核验 -->
      <template v-else-if="receiptCoverage">
        <div class="inspect-grid">
          <article class="inspect-card">
            <span class="stat-label">替代站</span>
            <strong data-testid="receipt-station">{{ receiptCoverage.替代站点 }}</strong>
            <p class="hint">{{ receiptCoverage.替代站类型 }} / {{ receiptCoverage.观测方式 }}</p>
          </article>
          <article class="inspect-card">
            <span class="stat-label">回执窗口分钟</span>
            <strong>{{ receiptCoverage.window_minutes }}</strong>
          </article>
          <article class="inspect-card">
            <span class="stat-label">实际覆盖分钟</span>
            <strong data-testid="coverage-minutes">{{ receiptCoverage.实际覆盖分钟 }}</strong>
            <p class="hint">与缺测窗口取交集，窗口外部分不计</p>
          </article>
          <article class="inspect-card">
            <span class="stat-label">是否计入覆盖</span>
            <strong>{{ receiptCoverage.counts_as_coverage ? '是（已核验）' : '否（未核验通过）' }}</strong>
          </article>
        </div>
        <p v-if="receiptCoverage.actual_covered" data-testid="receipt-actual-covered">
          实际覆盖：{{ receiptCoverage.actual_covered.start }} → {{ receiptCoverage.actual_covered.end }}
        </p>
      </template>

      <!-- 发航复核处理结果 -->
      <template v-if="reviewDetail">
        <div class="inspect-grid">
          <article class="inspect-card">
            <span class="stat-label">复核结论</span>
            <strong data-testid="review-conclusion">{{ reviewDetail.复核结论 || '—' }}</strong>
            <p class="hint">{{ reviewDetail.待办说明 }}</p>
          </article>
          <article class="inspect-card">
            <span class="stat-label">研判次数</span>
            <strong data-testid="review-count">{{ reviewDetail.研判次数 ?? 0 }}</strong>
          </article>
          <article class="inspect-card">
            <span class="stat-label">是否待重新研判</span>
            <strong>{{ reviewDetail.待重新研判 ? '是' : '否' }}</strong>
          </article>
          <article class="inspect-card">
            <span class="stat-label">复核状态</span>
            <strong data-testid="review-status">{{ activeRow.status }}</strong>
          </article>
        </div>

        <p data-testid="review-result">{{ reviewDetail.处理结果 || '尚未研判' }}</p>

        <h4>关联的替代观测回执</h4>
        <ul class="evidence-list" data-testid="review-receipts">
          <li v-for="item in reviewDetail.关联回执 || []" :key="String(item.receipt_id)">
            回执 #{{ item.receipt_id }} · {{ item.替代站点 }} · {{ item.status }} ·
            实际覆盖 {{ item.实际覆盖分钟 }} 分钟
            <template v-if="item.actual_covered">
              （{{ item.actual_covered.start }} → {{ item.actual_covered.end }}）
            </template>
          </li>
          <li v-if="!(reviewDetail.关联回执 || []).length" class="empty-state">尚未关联替代观测回执</li>
        </ul>

        <h4>尚不能认作可通行的区间</h4>
        <ul class="evidence-list" data-testid="review-blocked">
          <li v-for="item in reviewDetail.阻断区间 || []" :key="`${item.start}-${item.end}`">
            {{ item.start }} → {{ item.end }}（{{ item.minutes }} 分钟）：{{ item.reasons.join('；') }}
          </li>
          <li v-if="!(reviewDetail.阻断区间 || []).length" class="empty-state">暂无阻断区间</li>
        </ul>

        <h4>迟到的原站超警戒记录</h4>
        <ul class="evidence-list" data-testid="review-late-warnings">
          <li v-for="item in reviewDetail.迟到超警戒记录 || []" :key="String(item.reading_id)">
            {{ item.观测时间 }} {{ item.监测站点 }} {{ item.当前水位 }}（水位记录 #{{ item.reading_id }}）
          </li>
          <li v-if="!(reviewDetail.迟到超警戒记录 || []).length" class="empty-state">暂无迟到超警戒记录</li>
        </ul>

        <p v-if="reviewDetail.下一次复测" class="next-check" data-testid="review-next-check">
          下一次复测：
          <RouterLink :to="reviewDetail.下一次复测.path">{{ reviewDetail.下一次复测.text }}</RouterLink>
        </p>

        <div class="page-actions">
          <button
            v-if="meta.key === 'dispatch_review'"
            class="btn primary"
            type="button"
            data-testid="inspect-reassess"
            @click="reassess(activeRow)"
          >
            重新研判
          </button>
        </div>
      </template>

      <!-- 普通模块的跨模块链路 -->
      <pre v-if="pipelineData" class="inspect-json" data-testid="pipeline-json">{{ pipelineText }}</pre>
    </section>

    <div v-if="showCreate" class="modal-backdrop" data-testid="create-modal">
      <form class="modal" @submit.prevent="submitCreate">
        <h3>登记{{ meta.entity }}</h3>
        <label v-for="field in meta.fields" :key="field" class="create-field">
          <span>{{ field }}</span>
          <input v-model="createValues[field]" :data-testid="`create-${field}`" />
        </label>
        <label v-for="ref in refFields" :key="ref" class="create-field">
          <span>{{ ref }}</span>
          <input v-model="createValues[ref]" :data-testid="`create-${ref}`" :placeholder="`关联${ref}`" />
        </label>
        <p class="hint">缺测开始/结束、观测时间请使用 YYYY-MM-DD HH:MM；数据状态填「暂无读数」或「记录异常」。</p>
        <div class="page-actions">
          <button class="btn" type="button" @click="showCreate = false">取消</button>
          <button class="btn primary" data-testid="submit-create" type="submit" :disabled="creating">
            {{ creating ? '提交中…' : '确认登记' }}
          </button>
        </div>
      </form>
    </div>

    <footer class="page-foot">
      <span>共 {{ total }} 条{{ meta.name }}记录</span>
      <span v-if="errorMessage" class="error-text">{{ errorMessage }}</span>
    </footer>
  </section>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'

import {
  createEntry,
  downloadEntries,
  listEntries,
  moduleMeta,
  runAction as applyAction,
} from '@/api/backend-service'
import { fetchJson } from '@/api/client'
import type { EntryRow } from '@/data/types'

const props = defineProps<{ moduleKey: string }>()
const meta = moduleMeta(props.moduleKey)
const rows = ref<EntryRow[]>([])
const total = ref(0)
const errorMessage = ref('')
const filters = ref<Record<string, string>>({})
const filterFields = meta.fields.slice(0, 3)
const showCreate = ref(false)
const creating = ref(false)
const createValues = ref<Record<string, string>>({})
const activeRow = ref<EntryRow | null>(null)
const inspectError = ref('')

type Interval = { start: string; end: string; minutes: number }
type Segment = Interval & { passable: boolean; state: string; reasons: string[] }
type ReceiptSource = {
  receipt_id: number
  receipt_status: string
  替代站点: string
  替代站类型?: string
  观测方式?: string
  window: Interval
  actual_covered: Interval | null
  actual_minutes: number
  counts_as_coverage: boolean
}
type Evaluation = {
  found: boolean
  gap_id: number
  station: string
  data_state: string
  data_state_note: string
  window: Interval
  coverage_minutes: number
  raw_source_minutes: number
  uncovered_minutes: number
  not_passable_minutes: number
  passable_minutes: number
  late_warning_count: number
  receipts: ReceiptSource[]
  segments: Segment[]
  uncovered: Segment[]
  late_warnings: { reading_id: number; 观测时间: string; 监测站点: string; 当前水位: string }[]
  conclusion: string
  conclusion_label: string
  next_check: { path: string; action: string; text: string }
  summary_text: string
}
type ReviewDetail = {
  id: number
  复核结论?: string
  待办说明?: string
  处理结果?: string
  研判次数?: number
  待重新研判?: boolean
  关联回执?: { receipt_id: number; 替代站点: string; status: string; 实际覆盖分钟: number; actual_covered: Interval | null }[]
  阻断区间?: { start: string; end: string; minutes: number; reasons: string[] }[]
  迟到超警戒记录?: { reading_id: number; 观测时间: string; 监测站点: string; 当前水位: string }[]
  下一次复测?: { path: string; text: string }
}
type ReceiptCoverage = {
  found: boolean
  替代站点: string
  替代站类型?: string
  观测方式?: string
  window_minutes: number
  实际覆盖分钟: number
  counts_as_coverage: boolean
  actual_covered: Interval | null
}

const evaluation = ref<Evaluation | null>(null)
const reviewDetail = ref<ReviewDetail | null>(null)
const receiptCoverage = ref<ReceiptCoverage | null>(null)
const pipelineData = ref<unknown>(null)

const inspectHint = computed(() => {
  if (meta.key === 'observation_gap') {
    return '缺测窗口按分钟核对：只有替代观测回执覆盖的分钟才可放行，覆盖不到的部分保持待核。'
  }
  if (meta.key === 'substitute_receipt') {
    return '回执必须说明替代站和与缺测窗口的实际交集分钟，未核验的回执不计入覆盖。'
  }
  if (meta.key === 'dispatch_review') {
    return '重新研判会引用替代观测回执，列出尚不能认作可通行的区间，并给出下一次复测入口。'
  }
  return '查看该记录的跨模块链路。'
})
const pipelineText = computed(() =>
  pipelineData.value ? JSON.stringify(pipelineData.value, null, 2) : '',
)

// 跨模块引用字段（从模块配置读取）
const refFieldMap: Record<string, string[]> = {
  vessel: [],
  crew: ['vessel_id'],
  route: [],
  voyage: ['vessel_id', 'route_id'],
  lock_booking: ['voyage_id'],
  cargo_manifest: ['voyage_id'],
  load_plan: ['voyage_id', 'cargo_manifest_id'],
  fuel_supply: ['vessel_id', 'voyage_id'],
  port_berth: ['vessel_id', 'voyage_id'],
  water_gauge: ['route_id'],
  observation_gap: ['route_id'],
  substitute_receipt: ['gap_id'],
  dispatch_review: ['gap_id'],
  weather_alert: ['route_id'],
  cargo_damage: ['voyage_id', 'cargo_manifest_id'],
  maintenance: ['vessel_id'],
  toll_fee: ['voyage_id', 'vessel_id'],
  ais_track: ['voyage_id', 'vessel_id'],
  incident_log: ['voyage_id', 'route_id'],
  discharge: ['voyage_id', 'cargo_manifest_id'],
  season_ban: ['route_id'],
}
const refFields = computed(() => refFieldMap[meta.key] ?? [])

// Pipeline 面板：需要给每种模块拼出自己的路径
const pipelineLabels: Record<string, (id: number | string) => { label: string; path: string }> = {
  voyage: (id) => ({ label: '航次全程跟踪', path: `/api/pipeline/voyage/${id}/full-track` }),
  vessel: (id) => ({ label: '船舶运营全景', path: `/api/pipeline/vessel/${id}/panorama` }),
  cargo_damage: (id) => ({ label: '货损追溯链', path: `/api/pipeline/damage/${id}/trace` }),
  route: (id) => ({ label: '航线安全状态', path: `/api/pipeline/route/${id}/safety` }),
  cargo_manifest: (id) => ({ label: '运单装卸核验', path: `/api/pipeline/manifest/${id}/delivery-check` }),
}

function openCreate() {
  createValues.value = Object.fromEntries(meta.fields.map((field) => [field, '']))
  errorMessage.value = ''
  showCreate.value = true
}

function closeInspect() {
  activeRow.value = null
  evaluation.value = null
  reviewDetail.value = null
  receiptCoverage.value = null
  pipelineData.value = null
  inspectError.value = ''
}

async function inspect(row: EntryRow) {
  activeRow.value = row
  inspectError.value = ''
  evaluation.value = null
  reviewDetail.value = null
  receiptCoverage.value = null
  pipelineData.value = null
  try {
    if (meta.key === 'observation_gap') {
      evaluation.value = await fetchJson<Evaluation>(`/api/observation_gap/${row.id}/evaluation`)
    } else if (meta.key === 'substitute_receipt') {
      receiptCoverage.value = await fetchJson<ReceiptCoverage>(
        `/api/substitute_receipt/${row.id}/coverage`)
    } else if (meta.key === 'dispatch_review') {
      reviewDetail.value = await fetchJson<ReviewDetail>(`/api/dispatch_review/${row.id}`)
      const gapId = Number(row.gap_id ?? 0)
      if (gapId) {
        evaluation.value = await fetchJson<Evaluation>(
          `/api/observation_gap/${gapId}/evaluation`)
      }
    } else if (pipelineLabels[meta.key]) {
      pipelineData.value = await fetchJson(pipelineLabels[meta.key](row.id).path)
    }
  } catch (error) {
    inspectError.value = error instanceof Error ? error.message : '研判数据读取失败'
  }
}

async function reassess(row: EntryRow) {
  inspectError.value = ''
  try {
    const response = await fetchJson<{ ok: boolean; message: string; entry: ReviewDetail }>(
      `/api/dispatch_review/${row.id}/reassess`,
      { method: 'POST', body: JSON.stringify({}) },
    )
    if (!response.ok) throw new Error(response.message)
    reviewDetail.value = response.entry
    await reload()
    const fresh = rows.value.find((item) => Number(item.id) === Number(row.id))
    if (fresh) activeRow.value = fresh
  } catch (error) {
    inspectError.value = error instanceof Error ? error.message : '重新研判失败'
  }
}

// 执行动作：缺测 / 回执 / 复核的动作走通用动作接口，后端会做联动。
async function runAction(action: string, row: EntryRow) {
  errorMessage.value = ''
  try {
    const result = await applyAction(meta.key, Number(row.id), action)
    if (!result.ok) throw new Error(result.message)
    await reload()
    const fresh = rows.value.find((item) => Number(item.id) === Number(row.id))
    if (fresh) await inspect(fresh)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '操作失败'
  }
}

const stats = computed(() => [
  { label: meta.metrics[0], value: total.value },
  { label: meta.metrics[1], value: rows.value.filter((row) => row.status === meta.statuses[1]).length },
  {
    label: meta.metrics[2],
    value: rows.value.filter((row) => row.status === meta.statuses[meta.statuses.length - 1]).length,
  },
])
const statusSummary = computed(() =>
  meta.statuses.map((status) => ({
    status,
    count: rows.value.filter((row) => String(row.status) === status).length,
  })),
)

function resetFilters() {
  filters.value = {}
  void reload()
}

async function exportRows() {
  errorMessage.value = ''
  try {
    await downloadEntries(meta.key, filters.value)
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '导出失败'
  }
}

async function submitCreate() {
  creating.value = true
  errorMessage.value = ''
  try {
    const result = await createEntry(meta.key, createValues.value)
    if (!result.ok) throw new Error(result.message)
    showCreate.value = false
    await reload()
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '登记失败'
  } finally {
    creating.value = false
  }
}

async function reload() {
  errorMessage.value = ''
  try {
    const payload = await listEntries(meta.key, filters.value)
    rows.value = payload.items
    total.value = payload.total
  } catch (error) {
    errorMessage.value = error instanceof Error ? error.message : '业务列表读取失败'
  }
}

onMounted(reload)
</script>

<style scoped>
.row-active td { background: #eef4ff; }
.inspect-panel {
  margin-top: 16px;
  background: #fff;
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
}
.inspect-head { display: flex; justify-content: space-between; align-items: flex-start; }
.inspect-head h3 { margin: 0 0 4px; font-size: 15px; }
.inspect-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 10px; margin: 12px 0; }
.inspect-card { border: 1px solid var(--border); border-radius: 8px; padding: 10px; }
.inspect-card strong { display: block; margin-top: 4px; font-size: 15px; }
.hint { color: var(--muted); font-size: 12px; margin: 6px 0 0; }
.badge { font-size: 12px; background: #eef2f7; border-radius: 10px; padding: 2px 8px; margin-left: 6px; }
.segment-list, .evidence-list { list-style: none; padding: 0; margin: 0 0 12px; }
.segment { display: flex; gap: 10px; flex-wrap: wrap; padding: 6px 0; border-bottom: 1px solid #f0f2f5; font-size: 13px; }
.segment-state { font-weight: 600; }
.segment-state[data-passable="true"] { color: #1a7f37; }
.segment-state[data-passable="false"] { color: #b42318; }
.segment-reason { color: var(--muted); }
.evidence-list li { padding: 4px 0; font-size: 13px; }
.next-check { background: #f8fafc; border: 1px dashed var(--border); border-radius: 8px; padding: 8px 10px; font-size: 13px; }
.inspect-json { background: #0f172a; color: #e2e8f0; padding: 12px; border-radius: 8px; font-size: 12px; max-height: 320px; overflow: auto; }
</style>
