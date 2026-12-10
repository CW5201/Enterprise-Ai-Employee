<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">Skill 中心</h1>
        <div class="page-sub">
          查看企业技能目录、按输入 Schema 运行声明式技能，并审计每一步执行与审批状态
        </div>
      </div>
      <div class="head-actions">
        <el-button size="small" :loading="loading" @click="load(true)">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      :title="`技能数据加载失败：${loadError}`"
      type="error"
      :closable="false"
      show-icon
      class="mb-4"
    />
    <el-alert
      v-else-if="!loading && skills.length === 0"
      title="Skill Center 未启用（SKILLS_ENABLED=false）"
      description="在 config/settings.yaml 设置 skills.enabled=true（或环境变量 SKILLS_ENABLED=true）后，这里会显示内置技能目录。"
      type="info"
      :closable="false"
      show-icon
      class="mb-4"
    />

    <el-tabs v-model="tab" class="panel skill-tabs">
      <el-tab-pane label="技能目录" name="skills">
        <el-table
          v-if="skills.length"
          :data="skills"
          size="small"
          row-key="qualified_name"
        >
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="schema-box">
                <div class="subhead">输入 Schema</div>
                <pre class="code-block">{{ pretty(row.input_schema) }}</pre>
                <div class="subhead">步骤</div>
                <el-table :data="row.steps" size="small" class="steps-table">
                  <el-table-column prop="id" label="步骤" width="150" />
                  <el-table-column prop="capability" label="能力" min-width="150" />
                  <el-table-column prop="description" label="说明" min-width="200" show-overflow-tooltip />
                  <el-table-column label="风险" width="90">
                    <template #default="scope">
                      <el-tag size="small" :type="riskTag(scope.row.risk_level)">
                        {{ scope.row.risk_level }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="审批" width="90">
                    <template #default="scope">
                      <el-tag
                        size="small"
                        :type="scope.row.requires_approval || scope.row.risk_level === 'high' ? 'warning' : 'info'"
                      >
                        {{ scope.row.requires_approval || scope.row.risk_level === 'high' ? '需要' : '否' }}
                      </el-tag>
                    </template>
                  </el-table-column>
                  <el-table-column label="失败策略" width="110">
                    <template #default="scope">
                      {{ scope.row.on_error }}
                    </template>
                  </el-table-column>
                </el-table>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="qualified_name" label="技能" min-width="200" show-overflow-tooltip />
          <el-table-column prop="description" label="说明" min-width="240" show-overflow-tooltip />
          <el-table-column label="风险" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="riskTag(row.effective_risk)">
                {{ row.effective_risk }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="审批" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.requires_approval ? 'warning' : 'info'">
                {{ row.requires_approval ? '需要' : '否' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="所需权限" min-width="150">
            <template #default="{ row }">
              {{ row.permissions?.length ? row.permissions.join(', ') : '—' }}
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" text @click="openRun(row)">运行</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-else-if="!loading" class="panel-empty">暂无技能</div>
      </el-tab-pane>

      <el-tab-pane label="运行审计" name="audit">
        <div class="audit-head">
          <span class="page-sub">最近 {{ audit.length }} 条记录（参数已脱敏）</span>
        </div>
        <el-table v-if="audit.length" :data="audit" size="small">
          <el-table-column label="时间" width="180">
            <template #default="{ row }">{{ fmtTime(row.ts) }}</template>
          </el-table-column>
          <el-table-column prop="skill" label="技能" min-width="140" show-overflow-tooltip />
          <el-table-column prop="step_id" label="步骤" width="130">
            <template #default="{ row }">{{ row.step_id || '（运行汇总）' }}</template>
          </el-table-column>
          <el-table-column label="状态" width="140">
            <template #default="{ row }">
              <el-tag size="small" :type="statusTag(row.status)">
                {{ row.status }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="审批" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="row.approval_required ? 'warning' : 'info'">
                {{ row.approval_required ? '待审批' : '—' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="90">
            <template #default="{ row }">{{ fmtMs(row.duration_ms) }}</template>
          </el-table-column>
          <el-table-column prop="user" label="调用者" width="120" />
          <el-table-column prop="error" label="错误" min-width="180" show-overflow-tooltip />
        </el-table>
        <div v-else-if="!loading" class="panel-empty">暂无运行记录</div>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="runVisible" :title="runTitle" width="720px">
      <div v-if="selected" class="run-body">
        <div class="run-meta">
          <el-tag size="small" :type="riskTag(selected.effective_risk)">
            {{ selected.effective_risk }}
          </el-tag>
          <el-tag size="small" :type="selected.requires_approval ? 'warning' : 'info'">
            {{ selected.requires_approval ? '包含高风险步骤（需审批）' : '无高风险步骤' }}
          </el-tag>
          <span class="run-desc">{{ selected.description || '无说明' }}</span>
        </div>
        <div v-if="selected.permissions?.length" class="run-perms">
          需要权限：{{ selected.permissions.join(', ') }}
        </div>
        <div class="subhead">输入 Schema</div>
        <pre class="code-block">{{ pretty(selected.input_schema) }}</pre>

        <div class="subhead">输入（JSON 对象）</div>
        <el-input
          v-model="inputsText"
          type="textarea"
          :rows="6"
          placeholder='例如 {"top_n": 5}'
        />

        <div v-if="runError" class="panel-error mt-3">{{ runError }}</div>

        <div v-if="runResult" class="run-result mt-3">
          <div class="run-meta">
            <el-tag size="small" :type="statusTag(runResult.status)">
              {{ runResult.status }}
            </el-tag>
            <span class="run-desc">
              耗时 {{ fmtMs(runResult.duration_ms) }} · {{ runResult.steps.length }} 步
            </span>
          </div>

          <el-alert
            v-if="runResult.approval_required"
            title="该运行包含高风险步骤，已被审批门阻断，未执行任何写操作"
            description="审批队列将在 Phase 4 接入；当前只记录 approval_required，不会自动放行。"
            type="warning"
            :closable="false"
            show-icon
            class="mt-2"
          />

          <el-table :data="runResult.steps" size="small" class="mt-2">
            <el-table-column prop="step_id" label="步骤" width="130" />
            <el-table-column prop="capability" label="能力" min-width="140" />
            <el-table-column label="状态" width="140">
              <template #default="scope">
                <el-tag size="small" :type="statusTag(scope.row.status)">
                  {{ scope.row.status }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="风险" width="90">
              <template #default="scope">
                <el-tag size="small" :type="riskTag(scope.row.risk_level)">
                  {{ scope.row.risk_level }}
                </el-tag>
              </template>
            </el-table-column>
            <el-table-column label="审批" width="110">
              <template #default="scope">
                <el-tag
                  v-if="scope.row.approval"
                  size="small"
                  :type="scope.row.approval.approved ? 'success' : 'warning'"
                  :title="scope.row.approval.reason"
                >
                  {{ scope.row.approval.approved ? '已通过' : '待审批' }}
                </el-tag>
                <span v-else>—</span>
              </template>
            </el-table-column>
            <el-table-column label="耗时" width="90">
              <template #default="scope">{{ fmtMs(scope.row.duration_ms) }}</template>
            </el-table-column>
            <el-table-column prop="error" label="错误" min-width="180" show-overflow-tooltip />
          </el-table>

          <div class="subhead mt-2">运行输出</div>
          <pre class="code-block">{{ pretty(runResult.output) }}</pre>
          <div v-if="runResult.error" class="panel-error mt-2">{{ runResult.error }}</div>
        </div>
      </div>
      <template #footer>
        <el-button size="small" @click="runVisible = false">关闭</el-button>
        <el-button size="small" type="primary" :loading="running" @click="submitRun">
          运行技能
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { listSkillAudit, listSkills, parseSkillInputs, runSkill } from '@/api/skills'
import type {
  SkillAuditRecord,
  SkillDefinition,
  SkillRiskLevel,
  SkillRunResult,
} from '@/types'

const tab = ref('skills')
const loading = ref(true)
const loadError = ref('')
const skills = ref<SkillDefinition[]>([])
const audit = ref<SkillAuditRecord[]>([])

const runVisible = ref(false)
const selected = ref<SkillDefinition | null>(null)
const inputsText = ref('{}')
const running = ref(false)
const runError = ref('')
const runResult = ref<SkillRunResult | null>(null)

const runTitle = computed(() =>
  selected.value ? `运行 ${selected.value.qualified_name}` : '运行技能',
)

function riskTag(risk: SkillRiskLevel): 'success' | 'warning' | 'danger' | 'info' {
  if (risk === 'high') return 'danger'
  if (risk === 'medium') return 'warning'
  if (risk === 'low') return 'success'
  return 'info'
}

function statusTag(status: string): 'success' | 'warning' | 'danger' | 'info' {
  if (status === 'succeeded') return 'success'
  if (status === 'approval_required' || status === 'partial') return 'warning'
  if (status === 'failed') return 'danger'
  return 'info'
}

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}

function fmtTime(ts: number): string {
  if (!ts) return '—'
  return new Date(ts * 1000).toLocaleString()
}

function fmtMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined) return '—'
  return `${ms.toFixed(1)} ms`
}

async function load(refresh = false) {
  loading.value = true
  try {
    const [skillRows, auditRows] = await Promise.all([
      listSkills(refresh),
      listSkillAudit(100),
    ])
    skills.value = skillRows
    audit.value = auditRows
    loadError.value = ''
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

async function refreshAudit() {
  try {
    audit.value = await listSkillAudit(100)
  } catch {
    // The run result is already shown; a stale audit list is not fatal.
  }
}

function openRun(skill: SkillDefinition) {
  selected.value = skill
  inputsText.value = '{}'
  runError.value = ''
  runResult.value = null
  runVisible.value = true
}

async function submitRun() {
  if (!selected.value) return
  runError.value = ''
  runResult.value = null
  let inputs: Record<string, unknown>
  try {
    inputs = parseSkillInputs(inputsText.value)
  } catch (err) {
    runError.value = err instanceof Error ? err.message : String(err)
    return
  }
  running.value = true
  try {
    runResult.value = await runSkill(selected.value.name, { inputs })
    await refreshAudit()
  } catch (err) {
    runError.value = err instanceof Error ? err.message : String(err)
  } finally {
    running.value = false
  }
}

onMounted(() => load())
</script>

<style scoped>
.mb-4 {
  margin-bottom: var(--eae-space-4);
}

.mt-2 {
  margin-top: var(--eae-space-2);
}

.mt-3 {
  margin-top: var(--eae-space-3);
}

.skill-tabs {
  padding: var(--eae-space-3) var(--eae-space-4) var(--eae-space-4);
}

.audit-head {
  display: flex;
  justify-content: flex-end;
  margin-bottom: var(--eae-space-2);
}

.schema-box {
  padding: var(--eae-space-2) var(--eae-space-4);
  background: var(--eae-surface-alt);
}

.steps-table {
  margin-top: var(--eae-space-2);
}

.run-body {
  display: flex;
  flex-direction: column;
  gap: var(--eae-space-2);
}

.run-meta {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
  flex-wrap: wrap;
}

.run-desc {
  font-size: 13px;
  color: var(--eae-text-secondary);
}

.run-perms {
  font-size: 12px;
  color: var(--eae-text-secondary);
}

.run-result {
  border-top: 1px solid var(--eae-border);
  padding-top: var(--eae-space-3);
}
</style>
