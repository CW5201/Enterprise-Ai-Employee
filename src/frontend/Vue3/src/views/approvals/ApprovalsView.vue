<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">审批中心</h1>
        <div class="page-sub">
          高风险技能步骤在审批通过前绝不执行；这里是持久化的人工审批队列
        </div>
      </div>
      <div class="head-actions">
        <el-select v-model="statusFilter" size="small" class="status-select" @change="load()">
          <el-option label="全部状态" value="" />
          <el-option label="待审批" value="pending" />
          <el-option label="已通过" value="approved" />
          <el-option label="已拒绝" value="rejected" />
          <el-option label="已过期" value="expired" />
        </el-select>
        <el-button size="small" :loading="loading" @click="load()">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      :title="`审批数据加载失败：${loadError}`"
      type="error"
      :closable="false"
      show-icon
      class="mb-4"
    />
    <el-alert
      v-else-if="!loading && approvals.length === 0"
      title="当前没有审批记录"
      description="运行包含高风险步骤（如发送邮件、创建日程）的技能后，审批请求会出现在这里。"
      type="info"
      :closable="false"
      show-icon
      class="mb-4"
    />

    <div class="panel approvals-panel">
      <el-table
        v-if="approvals.length"
        :data="approvals"
        size="small"
        row-key="id"
        data-testid="approvals-table"
      >
        <el-table-column type="expand">
          <template #default="{ row }">
            <div class="detail-box">
              <div class="detail-grid">
                <div><span class="label">审批 ID</span>{{ row.id }}</div>
                <div><span class="label">运行 ID</span>{{ row.run_id }}</div>
                <div><span class="label">技能</span>{{ row.skill }}@{{ row.version }}</div>
                <div><span class="label">步骤 / 能力</span>{{ row.step_id }} · {{ row.capability }}</div>
                <div><span class="label">原因</span>{{ row.reason || '—' }}</div>
                <div><span class="label">审批意见</span>{{ row.comment || '—' }}</div>
              </div>
              <div class="subhead">脱敏后的审批载荷</div>
              <pre class="code-block">{{ pretty(row.payload) }}</pre>
            </div>
          </template>
        </el-table-column>
        <el-table-column label="创建时间" width="180">
          <template #default="{ row }">{{ fmtTime(row.created_at) }}</template>
        </el-table-column>
        <el-table-column prop="skill" label="技能" min-width="150" show-overflow-tooltip />
        <el-table-column prop="step_id" label="步骤" min-width="130" show-overflow-tooltip />
        <el-table-column label="风险" width="90">
          <template #default="{ row }">
            <el-tag size="small" :type="riskTag(row.risk_level)">
              {{ row.risk_level }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column label="状态" width="110">
          <template #default="{ row }">
            <el-tag size="small" :type="statusTag(row.status)">
              {{ statusText(row.status) }}
            </el-tag>
          </template>
        </el-table-column>
        <el-table-column prop="requested_by" label="申请人" width="120" />
        <el-table-column prop="decided_by" label="审批人" width="120" />
        <el-table-column label="过期时间" width="180">
          <template #default="{ row }">{{ fmtTime(row.expires_at) }}</template>
        </el-table-column>
        <el-table-column label="操作" width="170" fixed="right">
          <template #default="{ row }">
            <template v-if="isDecidable(row.status)">
              <el-button
                size="small"
                type="success"
                text
                :data-testid="`approve-${row.id}`"
                @click="openDecision(row, 'approved')"
              >
                通过
              </el-button>
              <el-button size="small" type="danger" text @click="openDecision(row, 'rejected')">
                拒绝
              </el-button>
            </template>
            <span v-else class="muted">已处理</span>
          </template>
        </el-table-column>
      </el-table>
      <div v-else-if="!loading" class="panel-empty">暂无审批</div>
    </div>

    <el-dialog v-model="decisionVisible" :title="decisionTitle" width="520px">
      <div v-if="selected" class="decision-body">
        <div class="decision-meta">
          <el-tag size="small" :type="riskTag(selected.risk_level)">
            {{ selected.risk_level }}
          </el-tag>
          <span class="muted">{{ selected.skill }} · {{ selected.step_id }}</span>
        </div>
        <div class="subhead">审批意见（可选）</div>
        <el-input v-model="comment" type="textarea" :rows="3" placeholder="填写通过 / 拒绝理由" />
        <div v-if="decisionError" class="panel-error mt-3">{{ decisionError }}</div>
      </div>
      <template #footer>
        <el-button size="small" @click="decisionVisible = false">取消</el-button>
        <el-button
          size="small"
          :type="decision === 'approved' ? 'success' : 'danger'"
          :loading="deciding"
          data-testid="decision-confirm"
          @click="submitDecision"
        >
          {{ decision === 'approved' ? '确认通过' : '确认拒绝' }}
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { approveApproval, isDecidable, listApprovals, rejectApproval } from '@/api/approvals'
import type { ApprovalRecord } from '@/types'

const loading = ref(true)
const loadError = ref('')
const approvals = ref<ApprovalRecord[]>([])
const statusFilter = ref('')

const decisionVisible = ref(false)
const selected = ref<ApprovalRecord | null>(null)
const decision = ref<'approved' | 'rejected'>('approved')
const comment = ref('')
const deciding = ref(false)
const decisionError = ref('')

const decisionTitle = computed(() =>
  decision.value === 'approved' ? '通过审批' : '拒绝审批',
)

function riskTag(risk: string): 'success' | 'warning' | 'danger' | 'info' {
  if (risk === 'high') return 'danger'
  if (risk === 'medium') return 'warning'
  if (risk === 'low') return 'success'
  return 'info'
}

function statusTag(status: string): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'approved') return 'success'
  if (status === 'pending') return 'warning'
  if (status === 'rejected') return 'danger'
  return 'info'
}

function statusText(status: string): string {
  if (status === 'pending') return '待审批'
  if (status === 'approved') return '已通过'
  if (status === 'rejected') return '已拒绝'
  if (status === 'expired') return '已过期'
  return status
}

function fmtTime(value: string | null | undefined): string {
  if (!value) return '—'
  const date = new Date(value)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString()
}

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

async function load() {
  loading.value = true
  try {
    approvals.value = await listApprovals(statusFilter.value || null)
    loadError.value = ''
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

function openDecision(record: ApprovalRecord, next: 'approved' | 'rejected') {
  selected.value = record
  decision.value = next
  comment.value = ''
  decisionError.value = ''
  decisionVisible.value = true
}

async function submitDecision() {
  if (!selected.value) return
  deciding.value = true
  decisionError.value = ''
  try {
    const updated =
      decision.value === 'approved'
        ? await approveApproval(selected.value.id, comment.value)
        : await rejectApproval(selected.value.id, comment.value)
    const index = approvals.value.findIndex((item) => item.id === updated.id)
    if (index >= 0) {
      approvals.value[index] = updated
    }
    decisionVisible.value = false
  } catch (err) {
    decisionError.value = err instanceof Error ? err.message : String(err)
  } finally {
    deciding.value = false
  }
}

onMounted(() => load())
</script>

<style scoped>
.mb-4 {
  margin-bottom: var(--eae-space-4);
}

.mt-3 {
  margin-top: var(--eae-space-3);
}

.status-select {
  width: 130px;
  margin-right: var(--eae-space-2);
}

.approvals-panel {
  padding: var(--eae-space-3) var(--eae-space-4) var(--eae-space-4);
}

.detail-box {
  padding: var(--eae-space-2) var(--eae-space-4);
  background: var(--eae-surface-alt);
}

.detail-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(260px, 1fr));
  gap: var(--eae-space-2);
  font-size: 13px;
}

.detail-grid .label {
  display: inline-block;
  min-width: 88px;
  color: var(--eae-text-secondary);
}

.decision-body {
  display: flex;
  flex-direction: column;
  gap: var(--eae-space-2);
}

.decision-meta {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
}

.muted {
  color: var(--eae-text-secondary);
  font-size: 12px;
}
</style>
