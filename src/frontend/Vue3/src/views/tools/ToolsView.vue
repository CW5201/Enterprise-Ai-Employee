<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">MCP 工具中心</h1>
        <div class="page-sub">
          查看已注册的 MCP 服务器与工具、按权限受控调用，并审计每一次调用
        </div>
      </div>
      <div class="head-actions">
        <el-button size="small" :loading="loading" @click="load(true)">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      :title="`MCP 数据加载失败：${loadError}`"
      type="error"
      :closable="false"
      show-icon
      class="mb-4"
    />
    <el-alert
      v-else-if="!loading && servers.length === 0"
      title="MCP Tool Center 未启用或未配置服务器（MCP_ENABLED=false）"
      description="在 config/settings.yaml 的 mcp.servers 中注册服务器并设置 MCP_ENABLED=true 后，这里会显示工具目录。"
      type="info"
      :closable="false"
      show-icon
      class="mb-4"
    />

    <el-tabs v-model="tab" class="panel mcp-tabs">
      <el-tab-pane label="服务器" name="servers">
        <el-table v-if="servers.length" :data="servers" size="small">
          <el-table-column prop="name" label="名称" min-width="150" />
          <el-table-column prop="transport" label="传输" width="100" />
          <el-table-column label="状态" width="100">
            <template #default="{ row }">
              <el-tag size="small" :type="row.reachable ? 'success' : 'danger'">
                {{ row.reachable ? '可达' : '不可达' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="启用" width="80">
            <template #default="{ row }">{{ row.enabled ? '是' : '否' }}</template>
          </el-table-column>
          <el-table-column prop="tool_count" label="工具数" width="90" />
          <el-table-column prop="error" label="错误" min-width="180" show-overflow-tooltip />
        </el-table>
        <div v-else-if="!loading" class="panel-empty">暂无服务器</div>
      </el-tab-pane>

      <el-tab-pane label="工具目录" name="tools">
        <el-table v-if="tools.length" :data="tools" size="small" row-key="qualified_name">
          <el-table-column type="expand">
            <template #default="{ row }">
              <div class="schema-box">
                <div class="subhead">输入 Schema</div>
                <pre class="code-block">{{ pretty(row.input_schema) }}</pre>
              </div>
            </template>
          </el-table-column>
          <el-table-column prop="qualified_name" label="工具" min-width="170" show-overflow-tooltip />
          <el-table-column prop="description" label="说明" min-width="220" show-overflow-tooltip />
          <el-table-column label="风险" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="riskTag(row.risk_level)">{{ row.risk_level }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="所需权限" min-width="150">
            <template #default="{ row }">
              {{ row.permissions?.length ? row.permissions.join(', ') : '—' }}
            </template>
          </el-table-column>
          <el-table-column label="操作" width="90">
            <template #default="{ row }">
              <el-button size="small" text @click="openCall(row)">调用</el-button>
            </template>
          </el-table-column>
        </el-table>
        <div v-else-if="!loading" class="panel-empty">暂无工具（服务器不可达或未配置）</div>
      </el-tab-pane>

      <el-tab-pane label="调用审计" name="audit">
        <div class="audit-head">
          <span class="page-sub">最近 {{ audit.length }} 条调用（参数已脱敏）</span>
        </div>
        <el-table v-if="audit.length" :data="audit" size="small">
          <el-table-column label="时间" width="180">
            <template #default="{ row }">{{ fmtTime(row.ts) }}</template>
          </el-table-column>
          <el-table-column prop="server" label="服务器" width="130" />
          <el-table-column prop="tool" label="工具" min-width="140" show-overflow-tooltip />
          <el-table-column label="结果" width="80">
            <template #default="{ row }">
              <el-tag size="small" :type="row.ok ? 'success' : 'danger'">
                {{ row.ok ? 'ok' : 'fail' }}
              </el-tag>
            </template>
          </el-table-column>
          <el-table-column label="风险" width="90">
            <template #default="{ row }">
              <el-tag size="small" :type="riskTag(row.risk_level)">{{ row.risk_level }}</el-tag>
            </template>
          </el-table-column>
          <el-table-column label="耗时" width="90">
            <template #default="{ row }">{{ fmtMs(row.duration_ms) }}</template>
          </el-table-column>
          <el-table-column prop="attempts" label="尝试" width="70" />
          <el-table-column prop="user" label="调用者" width="120" />
          <el-table-column prop="error" label="错误" min-width="180" show-overflow-tooltip />
        </el-table>
        <div v-else-if="!loading" class="panel-empty">暂无调用记录</div>
      </el-tab-pane>
    </el-tabs>

    <el-dialog v-model="callVisible" :title="callTitle" width="620px">
      <div v-if="selected" class="call-body">
        <div class="call-meta">
          <el-tag size="small" :type="riskTag(selected.risk_level)">
            {{ selected.risk_level }}
          </el-tag>
          <span class="call-desc">{{ selected.description || '无说明' }}</span>
        </div>
        <div v-if="selected.permissions?.length" class="call-perms">
          需要权限：{{ selected.permissions.join(', ') }}
        </div>
        <div class="subhead">输入 Schema</div>
        <pre class="code-block">{{ pretty(selected.input_schema) }}</pre>

        <div class="subhead">参数（JSON 对象）</div>
        <el-input
          v-model="argumentsText"
          type="textarea"
          :rows="6"
          placeholder='例如 {"sql": "SELECT 1"}'
        />

        <div v-if="callError" class="panel-error mt-3">{{ callError }}</div>
        <div v-if="callResult" class="call-result mt-3">
          <div class="call-meta">
            <el-tag size="small" :type="callResult.ok ? 'success' : 'danger'">
              {{ callResult.ok ? '调用成功' : '调用失败' }}
            </el-tag>
            <span class="call-desc">
              耗时 {{ fmtMs(callResult.duration_ms) }} · 尝试 {{ callResult.attempts }} 次
            </span>
          </div>
          <pre class="code-block mt-2">{{ pretty(callResult.data ?? callResult.error) }}</pre>
        </div>
      </div>
      <template #footer>
        <el-button size="small" @click="callVisible = false">关闭</el-button>
        <el-button size="small" type="primary" :loading="calling" @click="submitCall">
          执行调用
        </el-button>
      </template>
    </el-dialog>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import {
  callMcpTool,
  listMcpAudit,
  listMcpServers,
  listMcpTools,
  parseArguments,
} from '@/api/mcp'
import type {
  McpAuditRecord,
  McpCallResult,
  McpRiskLevel,
  McpServerStatus,
  McpTool,
} from '@/types'

const tab = ref('servers')
const loading = ref(true)
const loadError = ref('')
const servers = ref<McpServerStatus[]>([])
const tools = ref<McpTool[]>([])
const audit = ref<McpAuditRecord[]>([])

const callVisible = ref(false)
const selected = ref<McpTool | null>(null)
const argumentsText = ref('{}')
const calling = ref(false)
const callError = ref('')
const callResult = ref<McpCallResult | null>(null)

const callTitle = computed(() =>
  selected.value ? `调用 ${selected.value.qualified_name}` : '调用工具',
)

function riskTag(risk: McpRiskLevel): 'success' | 'warning' | 'danger' | 'info' {
  if (risk === 'high') return 'danger'
  if (risk === 'medium') return 'warning'
  if (risk === 'low') return 'success'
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
    const [serverRows, toolRows, auditRows] = await Promise.all([
      listMcpServers(refresh),
      listMcpTools(refresh),
      listMcpAudit(100),
    ])
    servers.value = serverRows
    tools.value = toolRows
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
    audit.value = await listMcpAudit(100)
  } catch {
    // The call result is already shown; a stale audit list is not fatal.
  }
}

function openCall(tool: McpTool) {
  selected.value = tool
  argumentsText.value = '{}'
  callError.value = ''
  callResult.value = null
  callVisible.value = true
}

async function submitCall() {
  if (!selected.value) return
  callError.value = ''
  callResult.value = null
  let args: Record<string, unknown>
  try {
    args = parseArguments(argumentsText.value)
  } catch (err) {
    callError.value = err instanceof Error ? err.message : String(err)
    return
  }
  calling.value = true
  try {
    callResult.value = await callMcpTool({
      server: selected.value.server,
      tool: selected.value.name,
      arguments: args,
    })
    await refreshAudit()
  } catch (err) {
    callError.value = err instanceof Error ? err.message : String(err)
  } finally {
    calling.value = false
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

.mcp-tabs {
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

.call-body {
  display: flex;
  flex-direction: column;
  gap: var(--eae-space-2);
}

.call-meta {
  display: flex;
  align-items: center;
  gap: var(--eae-space-2);
}

.call-desc {
  font-size: 13px;
  color: var(--eae-text-secondary);
}

.call-perms {
  font-size: 12px;
  color: var(--eae-text-secondary);
}

.call-result {
  border-top: 1px solid var(--eae-border);
  padding-top: var(--eae-space-3);
}
</style>
