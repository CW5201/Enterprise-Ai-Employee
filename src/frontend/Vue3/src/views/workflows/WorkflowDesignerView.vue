<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">工作流设计</h1>
        <div class="page-sub">
          只读查看声明式工作流的步骤、技能绑定与失败策略；从这里可直接在任务中心启动
        </div>
      </div>
      <div class="head-actions">
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>
    </div>

    <el-alert
      v-if="loadError"
      :title="`工作流定义加载失败：${loadError}`"
      type="error"
      :closable="false"
      show-icon
      class="mb-4"
    />
    <el-alert
      v-else-if="!loading && definitions.length === 0"
      title="工作流中心未启用（WORKFLOWS_ENABLED=false）"
      description="在 config/settings.yaml 设置 workflows.enabled=true（或环境变量 WORKFLOWS_ENABLED=true）后，这里会显示内置工作流定义。"
      type="info"
      :closable="false"
      show-icon
      class="mb-4"
    />

    <div v-if="definitions.length" class="designer-layout">
      <div class="panel definition-list">
        <div class="subhead">工作流定义</div>
        <button
          v-for="definition in definitions"
          :key="definition.qualified_name"
          type="button"
          class="definition-item"
          :class="{ active: selected?.qualified_name === definition.qualified_name }"
          @click="selected = definition"
        >
          <span class="definition-name">{{ definition.name }}</span>
          <span class="muted">{{ definition.qualified_name }}</span>
        </button>
      </div>

      <div v-if="selected" class="panel pipeline-panel">
        <div class="pipeline-head">
          <div>
            <div class="definition-name">{{ selected.name }}</div>
            <div class="muted">{{ selected.qualified_name }}</div>
          </div>
          <el-button size="small" type="primary" @click="launch(selected)">
            在任务中心启动
          </el-button>
        </div>
        <div class="definition-desc">{{ selected.description }}</div>

        <div class="subhead">步骤流水线</div>
        <div class="pipeline">
          <div
            v-for="(step, index) in selected.steps"
            :key="step.id"
            class="pipeline-step"
          >
            <div class="pipeline-index">{{ index + 1 }}</div>
            <div class="pipeline-body">
              <div class="step-title">
                <span class="step-id">{{ step.id }}</span>
                <el-tag size="small" type="info">{{ step.skill }}<template v-if="step.version">@{{ step.version }}</template></el-tag>
                <el-tag v-if="step.on_error === 'skip'" size="small" type="warning">失败跳过</el-tag>
                <el-tag v-else size="small" type="success">失败终止</el-tag>
              </div>
              <div class="step-desc">{{ step.description || '—' }}</div>
              <div v-if="step.when !== null && step.when !== undefined" class="step-guard">
                执行条件：<code>{{ pretty(step.when) }}</code>
              </div>
              <pre class="code-block step-inputs">{{ pretty(step.inputs) }}</pre>
            </div>
          </div>
        </div>
      </div>
      <div v-else class="panel pipeline-panel">
        <div class="panel-empty">选择左侧工作流查看步骤</div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { listWorkflows } from '@/api/workflows'
import type { WorkflowDefinition } from '@/types'

const router = useRouter()
const loading = ref(true)
const loadError = ref('')
const definitions = ref<WorkflowDefinition[]>([])
const selected = ref<WorkflowDefinition | null>(null)

function pretty(value: unknown): string {
  try {
    return JSON.stringify(value ?? {}, null, 2)
  } catch {
    return String(value)
  }
}

async function load() {
  loading.value = true
  try {
    definitions.value = await listWorkflows()
    loadError.value = ''
    if (!selected.value && definitions.value.length) {
      selected.value = definitions.value[0]
    } else if (selected.value) {
      selected.value =
        definitions.value.find(
          (item) => item.qualified_name === selected.value!.qualified_name,
        ) ?? definitions.value[0] ?? null
    }
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

function launch(definition: WorkflowDefinition) {
  void router.push({ path: '/workflows', query: { workflow: definition.key } })
}

onMounted(() => load())
</script>

<style scoped>
.mb-4 {
  margin-bottom: var(--eae-space-4);
}

.designer-layout {
  display: grid;
  grid-template-columns: minmax(200px, 260px) 1fr;
  gap: var(--eae-space-3);
  align-items: start;
}

.definition-list {
  padding: var(--eae-space-3);
}

.definition-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
  width: 100%;
  padding: var(--eae-space-2) var(--eae-space-3);
  margin-top: var(--eae-space-1);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  background: var(--eae-surface);
  text-align: left;
  cursor: pointer;
}

.definition-item.active {
  border-color: var(--eae-primary);
  background: var(--eae-primary-light);
}

.definition-name {
  font-size: 14px;
  font-weight: 600;
  color: var(--eae-text-primary);
}

.pipeline-panel {
  padding: var(--eae-space-3) var(--eae-space-4) var(--eae-space-4);
}

.pipeline-head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: var(--eae-space-2);
}

.definition-desc {
  margin: var(--eae-space-2) 0;
  color: var(--eae-text-secondary);
  font-size: 13px;
}

.pipeline {
  display: flex;
  flex-direction: column;
  gap: var(--eae-space-2);
}

.pipeline-step {
  display: flex;
  gap: var(--eae-space-3);
}

.pipeline-index {
  flex: 0 0 auto;
  width: 26px;
  height: 26px;
  border-radius: 50%;
  background: var(--eae-primary);
  color: #fff;
  font-size: 12px;
  font-weight: 600;
  display: flex;
  align-items: center;
  justify-content: center;
}

.pipeline-body {
  flex: 1;
  min-width: 0;
  border-left: 2px solid var(--eae-border);
  padding-left: var(--eae-space-3);
  padding-bottom: var(--eae-space-2);
}

.step-title {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: var(--eae-space-2);
}

.step-id {
  font-weight: 600;
  font-size: 13px;
  color: var(--eae-text-primary);
}

.step-desc {
  margin: var(--eae-space-1) 0;
  color: var(--eae-text-secondary);
  font-size: 13px;
}

.step-guard {
  font-size: 12px;
  color: var(--eae-text-secondary);
}

.step-inputs {
  margin-top: var(--eae-space-1);
  max-height: 180px;
  overflow: auto;
}

.muted {
  color: var(--eae-text-secondary);
  font-size: 12px;
}
</style>
