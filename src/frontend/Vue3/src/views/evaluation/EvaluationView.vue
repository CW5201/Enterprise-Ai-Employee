<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">实验评测</h1>
        <div class="page-sub">Phase 5 基线 / 消融对比（数据来自本地 artifacts）</div>
      </div>
      <el-button size="small" :loading="loading" @click="load">刷新</el-button>
    </div>

    <el-alert
      v-if="loadError"
      :title="`评测数据加载失败：${loadError}`"
      type="error"
      :closable="false"
      show-icon
      class="mt-4"
    />
    <el-alert
      v-else-if="!loading && !summary?.available"
      title="评测结果不可用（artifacts 未生成或被 gitignore）"
      type="info"
      :closable="false"
      show-icon
      class="mt-4"
    />

    <!-- Phase 6.5: task-ified runs (independent of the artifacts above) -->
    <div class="panel runs-panel">
      <div class="panel-head">评测任务</div>
      <div class="run-toolbar">
        <el-select
          v-model="runForm.system"
          size="small"
          placeholder="选择系统"
          class="run-system"
        >
          <el-option
            v-for="s in systems"
            :key="s.name"
            :label="s.name"
            :value="s.name"
          >
            <span>{{ s.name }}</span>
            <span class="run-option-kind">{{ s.kind }}</span>
          </el-option>
        </el-select>
        <el-input-number
          v-model="runForm.limit"
          :min="1"
          :max="500"
          size="small"
          controls-position="right"
          class="run-limit"
        />
        <el-switch
          v-model="runForm.offline"
          size="small"
          active-text="离线确定性"
        />
        <el-button
          type="primary"
          size="small"
          :loading="creating"
          :disabled="!runForm.system"
          @click="createRun"
        >
          新建评测
        </el-button>
        <el-button size="small" :loading="runsLoading" @click="refreshRuns">
          刷新
        </el-button>
      </div>
      <el-alert
        v-if="runsError"
        :title="`评测任务加载失败：${runsError}`"
        type="error"
        :closable="false"
        show-icon
        class="runs-alert"
      />
      <div class="table-scroll">
        <el-table
          :data="runs"
          size="small"
          empty-text="暂无评测任务"
          @row-click="selectRun"
        >
          <el-table-column prop="system" label="系统" width="180" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="statusType(row.status)">
                {{ statusLabel(row.status) }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="进度" width="170">
            <template #default="{ row }">
              <el-progress
                :percentage="Math.round((row.progress ?? 0) * 100)"
                :status="row.status === 'failed' ? 'exception' : undefined"
                :stroke-width="8"
              />
            </template>
          </el-table-column>
          <el-table-column label="任务" width="100">
            <template #default="{ row }">
              {{ row.completed_tasks }}/{{ row.total_tasks || row.task_limit }}
            </template>
          </el-table-column>
          <el-table-column label="失败" width="70">
            <template #default="{ row }">{{ row.failed_tasks }}</template>
          </el-table-column>
          <el-table-column label="成功率" width="90">
            <template #default="{ row }">
              {{ pct(row.summary?.overall?.task_success_rate) }}
            </template>
          </el-table-column>
          <el-table-column prop="created_at" label="创建时间" min-width="170" />
          <el-table-column label="操作" width="80">
            <template #default="{ row }">
              <el-button
                link
                type="primary"
                size="small"
                @click.stop="selectRun(row)"
              >
                详情
              </el-button>
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <!-- Selected run: metrics + failure cases -->
    <div v-if="selectedRun" class="panel">
      <div class="panel-head">
        评测详情 · {{ selectedRun.system }}
        <el-button link size="small" @click="selectedRun = null">关闭</el-button>
      </div>
      <el-alert
        v-if="selectedRun.error"
        :title="selectedRun.error"
        type="error"
        :closable="false"
        show-icon
        class="runs-alert"
      />
      <div class="run-metrics">
        <div class="run-metric">
          <span class="run-metric-label">状态</span>
          <el-tag size="small" :type="statusType(selectedRun.status)">
            {{ statusLabel(selectedRun.status) }}
          </el-tag>
        </div>
        <div class="run-metric">
          <span class="run-metric-label">任务成功率</span>
          <span>{{ pct(selectedRun.summary?.overall?.task_success_rate) }}</span>
        </div>
        <div class="run-metric">
          <span class="run-metric-label">路由准确率</span>
          <span>{{ pct(selectedRun.summary?.overall?.route_accuracy) }}</span>
        </div>
        <div class="run-metric">
          <span class="run-metric-label">答案精确匹配</span>
          <span>{{ pct(selectedRun.summary?.overall?.answer_exact) }}</span>
        </div>
        <div class="run-metric">
          <span class="run-metric-label">工具 F1</span>
          <span>{{ selectedRun.summary?.overall?.tool_f1?.toFixed(3) ?? '—' }}</span>
        </div>
        <div class="run-metric">
          <span class="run-metric-label">平均耗时</span>
          <span>
            {{ selectedRun.summary?.overall?.latency_total_ms_mean?.toFixed(0) ?? '—' }}
            ms
          </span>
        </div>
      </div>
      <div class="panel-sub">失败案例（{{ selectedRun.failure_count }}）</div>
      <div class="table-scroll">
        <el-table :data="selectedRun.failures" size="small" empty-text="没有失败案例">
          <el-table-column prop="task_id" label="任务" width="160" />
          <el-table-column prop="task_type" label="类型" width="110" />
          <el-table-column label="路由" width="80">
            <template #default="{ row }">
              {{ row.route_correct ? '正确' : '错误' }}
            </template>
          </el-table-column>
          <el-table-column label="失败分类" min-width="200">
            <template #default="{ row }">
              {{ (row.failure_categories as string[]).join(', ') || '—' }}
            </template>
          </el-table-column>
          <el-table-column label="错误" min-width="220">
            <template #default="{ row }">
              {{ (row.errors as string[]).join('; ') || '—' }}
            </template>
          </el-table-column>
        </el-table>
      </div>
    </div>

    <template v-if="summary?.available">
      <!-- Baselines -->
      <div class="panel">
        <div class="panel-head">基线系统</div>
        <div class="table-scroll">
        <el-table :data="baselineRows" size="small">
          <el-table-column prop="name" label="系统" width="180" />
          <el-table-column label="任务成功率" width="110">
            <template #default="{ row }">{{ pct(row.m.task_success_rate) }}</template>
          </el-table-column>
          <el-table-column label="路由准确率" width="110">
            <template #default="{ row }">{{ pct(row.m.route_accuracy) }}</template>
          </el-table-column>
          <el-table-column label="答案精确匹配" width="110">
            <template #default="{ row }">{{ pct(row.m.answer_exact) }}</template>
          </el-table-column>
          <el-table-column label="证据归因准确率" width="130">
            <template #default="{ row }">{{ pct(row.m.evidence_attribution_accuracy) }}</template>
          </el-table-column>
          <el-table-column label="错误率" width="100">
            <template #default="{ row }">{{ pct(row.m.error_rate) }}</template>
          </el-table-column>
          <el-table-column label="平均 LLM 调用" width="120">
            <template #default="{ row }">{{ row.m.llm_calls_avg?.toFixed(1) ?? '—' }}</template>
          </el-table-column>
          <el-table-column label="平均耗时 (ms)" min-width="120">
            <template #default="{ row }">{{ row.m.latency_total_ms_mean?.toFixed(0) ?? '—' }}</template>
          </el-table-column>
        </el-table>
        </div>
      </div>

      <!-- Ablations -->
      <div v-if="ablationRows.length" class="panel">
        <div class="panel-head">消融实验</div>
        <div class="table-scroll">
        <el-table :data="ablationRows" size="small">
          <el-table-column prop="name" label="配置" width="180" />
          <el-table-column label="任务成功率" width="110">
            <template #default="{ row }">{{ pct(row.m.task_success_rate) }}</template>
          </el-table-column>
          <el-table-column label="路由准确率" width="110">
            <template #default="{ row }">{{ pct(row.m.route_accuracy) }}</template>
          </el-table-column>
          <el-table-column label="答案精确匹配" width="110">
            <template #default="{ row }">{{ pct(row.m.answer_exact) }}</template>
          </el-table-column>
          <el-table-column label="证据归因准确率" width="130">
            <template #default="{ row }">{{ pct(row.m.evidence_attribution_accuracy) }}</template>
          </el-table-column>
          <el-table-column label="平均耗时 (ms)" min-width="120">
            <template #default="{ row }">{{ row.m.latency_total_ms_mean?.toFixed(0) ?? '—' }}</template>
          </el-table-column>
        </el-table>
        </div>
      </div>

      <!-- Baseline comparison chart -->
      <div v-if="baselineRows.length >= 2" class="panel">
        <div class="panel-head">基线对比（任务成功率）</div>
        <div ref="chartRef" class="chart" />
      </div>

      <!-- Verification summary -->
      <div v-if="Object.keys(summary.verification).length" class="panel">
        <div class="panel-head">Phase 4 验证指标</div>
        <div class="verif-grid">
          <div v-for="(entry, sys) in summary.verification" :key="sys" class="verif-card">
            <div class="verif-name">{{ sys }}</div>
            <div class="verif-metric">支持准确率：{{ pct(entry.support_accuracy) }}</div>
            <div class="verif-metric">不支持检测 F1：{{ pct(entry.unsupported_detection_f1) }}</div>
            <div class="verif-metric">冲突检测准确率：{{ pct(entry.conflict_detection_accuracy) }}</div>
            <div class="verif-metric">证据归因：{{ pct(entry.evidence_attribution_accuracy) }}</div>
          </div>
        </div>
      </div>

      <!-- Experiment report link -->
      <div v-if="summary.report_path" class="panel">
        <div class="panel-head">实验报告</div>
        <div class="report-link-row">
          <el-tag size="small" type="info">{{ summary.report_path }}</el-tag>
          <span class="report-note">Markdown 报告由离线评测脚本生成，不在此处渲染全文</span>
        </div>
        <pre v-if="summary.report_excerpt" class="report-excerpt">{{ summary.report_excerpt.slice(0, 1200) }}…</pre>
      </div>
    </template>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref } from 'vue'
import * as echarts from 'echarts'
import {
  createEvaluationRun,
  getEvaluationRun,
  getEvaluationRuns,
  getEvaluationSystems,
  getEvaluationSummary,
} from '@/api/evaluation'
import type {
  EvaluationEntry,
  EvaluationRun,
  EvaluationRunDetail,
  EvaluationSummary,
  EvaluationSystem,
} from '@/types'

const summary = ref<EvaluationSummary | null>(null)
// Start in the loading state: these pages fetch in onMounted, and a `false`
// initial value made the "results unavailable" alert flash on first paint.
const loading = ref(true)
const loadError = ref('')

const chartRef = ref<HTMLDivElement | null>(null)
let chart: echarts.ECharts | null = null

// --- Phase 6.5: task-ified runs -----------------------------------------

const systems = ref<EvaluationSystem[]>([])
const runs = ref<EvaluationRun[]>([])
const runsLoading = ref(false)
const creating = ref(false)
const runsError = ref('')
const selectedRun = ref<EvaluationRunDetail | null>(null)
const runForm = reactive({ system: '', limit: 25, offline: true })
let pollTimer: ReturnType<typeof setInterval> | null = null

const ACTIVE_STATUSES = new Set(['queued', 'running'])
const STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  completed: '已完成',
  failed: '失败',
}

function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status
}

function statusType(
  status: string,
): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'completed') return 'success'
  if (status === 'running') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

interface MetricRow {
  name: string
  m: EvaluationEntry['metrics']
}

const baselineRows = computed<MetricRow[]>(() => {
  if (!summary.value) return []
  return Object.entries(summary.value.baselines).map(([name, entry]) => ({
    name,
    m: entry.metrics,
  }))
})

const ablationRows = computed<MetricRow[]>(() => {
  if (!summary.value) return []
  return Object.entries(summary.value.ablations).map(([name, entry]) => ({
    name,
    m: entry.metrics,
  }))
})

function pct(v?: number): string {
  if (v == null) return '—'
  return `${(v * 100).toFixed(1)}%`
}

async function load() {
  loading.value = true
  try {
    summary.value = await getEvaluationSummary()
    await nextTick()
    renderChart()
    loadError.value = ''
  } catch (err) {
    // Do not swallow: "no artifacts yet" and "API unreachable" must differ.
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

async function loadSystems() {
  try {
    systems.value = await getEvaluationSystems()
    if (!runForm.system && systems.value.length) {
      runForm.system = systems.value.some((s) => s.name === 'A_full')
        ? 'A_full'
        : systems.value[0].name
    }
  } catch (err) {
    runsError.value = err instanceof Error ? err.message : String(err)
  }
}

function syncPolling() {
  // Poll only while a run is queued / running, so an idle page is silent.
  const active = runs.value.some((r) => ACTIVE_STATUSES.has(r.status))
  if (active && !pollTimer) {
    pollTimer = setInterval(() => {
      void refreshRuns()
    }, 3000)
  } else if (!active && pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

async function refreshRuns() {
  runsLoading.value = true
  try {
    const data = await getEvaluationRuns({ limit: 20 })
    runs.value = data.items
    runsError.value = ''
    syncPolling()
  } catch (err) {
    runsError.value = err instanceof Error ? err.message : String(err)
  } finally {
    runsLoading.value = false
  }
  // Keep an open detail in sync while its run is still executing.
  const open = selectedRun.value
  if (open && ACTIVE_STATUSES.has(open.status)) {
    await refreshSelected()
  }
}

async function refreshSelected() {
  const open = selectedRun.value
  if (!open) return
  try {
    selectedRun.value = await getEvaluationRun(open.id)
  } catch {
    // The list refresh already surfaces connectivity errors; keep the
    // previously loaded detail rather than blanking the panel.
  }
}

async function createRun() {
  if (!runForm.system) return
  creating.value = true
  try {
    const run = await createEvaluationRun({
      system: runForm.system,
      limit: runForm.limit,
      offline: runForm.offline,
    })
    runs.value = [run, ...runs.value.filter((r) => r.id !== run.id)]
    runsError.value = ''
    syncPolling()
  } catch (err) {
    runsError.value = err instanceof Error ? err.message : String(err)
  } finally {
    creating.value = false
  }
}

async function selectRun(run: EvaluationRun) {
  try {
    selectedRun.value = await getEvaluationRun(run.id)
  } catch (err) {
    runsError.value = err instanceof Error ? err.message : String(err)
  }
}

function renderChart() {
  if (!chartRef.value || !summary.value?.available) return
  const rows = baselineRows.value
  if (!rows.length) return
  // When the v-if (baselineRows.length >= 2) toggles, the canvas element is
  // destroyed and recreated.  The previously-created ECharts instance is
  // bound to the old element, so re-init when the DOM node has changed
  // (an "Instance not found" / stale-canvas error otherwise).
  if (chart && chart.getDom() !== chartRef.value) {
    chart.dispose()
    chart = null
  }
  if (!chart) {
    chart = echarts.init(chartRef.value)
  }
  chart.setOption({
    grid: { left: 60, right: 16, top: 24, bottom: 60 },
    xAxis: {
      type: 'category',
      data: rows.map((r) => r.name),
      axisLabel: { fontSize: 11, rotate: 20 },
    },
    yAxis: { type: 'value', max: 1, axisLabel: { formatter: '{value}' } },
    tooltip: { trigger: 'axis' },
    series: [
      {
        type: 'bar',
        data: rows.map((r) => r.m.task_success_rate ?? 0),
        barWidth: 28,
        itemStyle: { color: '#2563eb' },
        label: {
          show: true,
          position: 'top',
          formatter: (p: { value: number }) => `${(p.value * 100).toFixed(1)}%`,
        },
      },
    ],
  })
}

function onResize() {
  chart?.resize()
}

onMounted(() => {
  window.addEventListener('resize', onResize)
  load()
  loadSystems()
  refreshRuns()
})
onBeforeUnmount(() => {
  window.removeEventListener('resize', onResize)
  if (pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
  chart?.dispose()
  chart = null
})
</script>

<style scoped>
.table-scroll {
  overflow-x: auto;
}

/* --- Phase 6.5: task-ified runs --- */
.runs-panel {
  margin-top: var(--eae-space-4);
}

.run-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: var(--eae-space-2);
  margin-bottom: var(--eae-space-3);
}

.run-system {
  width: 200px;
}

.run-limit {
  width: 120px;
}

.run-option-kind {
  float: right;
  color: var(--eae-text-muted);
  font-size: 12px;
  margin-left: var(--eae-space-3);
}

.runs-alert {
  margin-bottom: var(--eae-space-3);
}

.run-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(180px, 100%), 1fr));
  gap: var(--eae-space-3);
  margin-bottom: var(--eae-space-3);
}

.run-metric {
  display: flex;
  flex-direction: column;
  gap: 4px;
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: var(--eae-space-2) var(--eae-space-3);
  font-size: 13px;
  color: var(--eae-text-primary);
  font-variant-numeric: tabular-nums;
}

.run-metric-label {
  font-size: 12px;
  color: var(--eae-text-secondary);
}

.panel-sub {
  font-size: 13px;
  font-weight: 600;
  color: var(--eae-text-secondary);
  margin-bottom: var(--eae-space-2);
}

.chart {
  height: 240px;
}

.verif-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(220px, 100%), 1fr));
  gap: var(--eae-space-3);
}

.verif-card {
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: var(--eae-space-3);
}

.verif-name {
  font-size: 13px;
  font-weight: 600;
  margin-bottom: var(--eae-space-2);
  color: var(--eae-text-primary);
}

.verif-metric {
  font-size: 12px;
  color: var(--eae-text-secondary);
  line-height: 1.8;
  font-variant-numeric: tabular-nums;
}

.report-link-row {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
  margin-bottom: var(--eae-space-2);
}

.report-note {
  font-size: 12px;
  color: var(--eae-text-muted);
}

.report-excerpt {
  background: var(--eae-surface-alt);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: var(--eae-space-3);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
  max-height: 300px;
  overflow-y: auto;
  color: var(--eae-text-secondary);
}
</style>
