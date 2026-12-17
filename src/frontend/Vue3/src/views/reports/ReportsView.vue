<template>
  <div>
    <div class="page-head">
      <div>
        <h1 class="page-title">报告中心</h1>
        <div class="page-sub">
          每次完成的任务都会生成一份执行报告（回答 + 证据来源 + 校验结论）
        </div>
      </div>
      <div class="head-actions">
        <el-button size="small" :loading="loading" @click="load">刷新</el-button>
      </div>
    </div>

    <div v-if="reports.length" class="panel">
      <el-table :data="reports" size="small" @row-click="(r: ReportRecord) => openReport(r)">
        <el-table-column prop="title" label="报告" min-width="220" show-overflow-tooltip />
        <el-table-column prop="request_id" label="请求 ID" width="240" show-overflow-tooltip />
        <el-table-column label="证据" width="70">
          <template #default="{ row }">{{ row.evidence_count }}</template>
        </el-table-column>
        <el-table-column label="校验结论" min-width="170">
          <template #default="{ row }">
            支持 {{ row.supported_claims }} / 不支持 {{ row.unsupported_claims }} / 冲突
            {{ row.conflicts }}
          </template>
        </el-table-column>
        <el-table-column prop="created_at" label="生成时间" width="180" />
        <el-table-column label="操作" width="150">
          <template #default="{ row }">
            <el-button size="small" text @click.stop="openReport(row)">预览</el-button>
            <el-button
              size="small"
              text
              :loading="downloadingId === row.id"
              :data-testid="`download-${row.id}`"
              @click.stop="download(row)"
            >
              下载
            </el-button>
          </template>
        </el-table-column>
      </el-table>
    </div>
    <div v-else-if="loadError" class="empty-card panel-error">{{ loadError }}</div>
    <div v-else-if="!loading" class="empty-card">
      暂无报告。在「AI 任务」页提交一条任务后，这里会出现可预览、可下载的执行报告。
    </div>

    <el-drawer v-model="detailVisible" :title="selected?.title || '报告预览'" size="560px">
      <div v-if="detailLoading" class="panel-empty">加载中…</div>
      <div v-else-if="detailError" class="panel-empty panel-error">{{ detailError }}</div>
      <template v-else-if="detail">
        <div class="report-meta">
          <div class="kv"><span>请求 ID</span><span>{{ detail.request_id }}</span></div>
          <div class="kv"><span>生成时间</span><span>{{ detail.created_at }}</span></div>
          <div class="kv"><span>证据条数</span><span>{{ detail.evidence_count }}</span></div>
          <div class="kv"><span>正文长度</span><span>{{ detail.content_chars }} 字符</span></div>
        </div>

        <div
          v-if="detail.markdown"
          class="report-body markdown-body"
          v-html="renderedMarkdown"
        ></div>
        <div v-else class="panel-empty">该报告装配失败，正文为空。</div>

        <el-button
          class="mt-4"
          size="small"
          :loading="downloadingId === detail.id"
          @click="download(detail)"
        >
          下载 Markdown 文件
        </el-button>
      </template>
    </el-drawer>
  </div>
</template>

<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { downloadReport, getReport, listReports, saveBlob } from '@/api/reports'
import { renderMarkdown } from '@/utils/markdown'
import type { ReportDetail, ReportRecord } from '@/types'

const reports = ref<ReportRecord[]>([])
// Start in the loading state so "no reports" does not flash before the
// initial fetch in onMounted resolves.
const loading = ref(true)
const loadError = ref('')

const detailVisible = ref(false)
const detail = ref<ReportDetail | null>(null)
const detailLoading = ref(false)
const detailError = ref('')
const selected = ref<ReportRecord | null>(null)

const downloadingId = ref('')

const renderedMarkdown = computed(() =>
  detail.value?.markdown ? renderMarkdown(detail.value.markdown) : '',
)

function fileName(id: string): string {
  return `report-${id.slice(0, 8)}.md`
}

async function load() {
  loading.value = true
  try {
    reports.value = await listReports()
    loadError.value = ''
  } catch (err) {
    // Do not swallow: "no reports yet" and "API unreachable" must look different.
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    loading.value = false
  }
}

async function openReport(row: ReportRecord) {
  selected.value = row
  detail.value = null
  detailError.value = ''
  detailLoading.value = true
  detailVisible.value = true
  try {
    detail.value = await getReport(row.id)
  } catch (err) {
    detailError.value = err instanceof Error ? err.message : String(err)
  } finally {
    detailLoading.value = false
  }
}

async function download(row: { id: string }) {
  downloadingId.value = row.id
  try {
    // fetch + blob: the download endpoint needs the bearer header (Phase 7.3).
    saveBlob(await downloadReport(row.id), fileName(row.id))
  } catch (err) {
    loadError.value = err instanceof Error ? err.message : String(err)
  } finally {
    downloadingId.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.report-meta {
  display: flex;
  flex-direction: column;
  gap: var(--eae-space-2);
  margin-bottom: var(--eae-space-4);
}

.kv {
  display: flex;
  gap: var(--eae-space-3);
  font-size: 13px;
  border-bottom: 1px solid var(--eae-border);
  padding-bottom: 6px;
}

.kv span:first-child {
  flex: 0 0 90px;
  color: var(--eae-text-secondary);
}

.kv span:last-child {
  word-break: break-all;
}

/* Rendered Markdown (safe subset, see utils/markdown.ts). */
.report-body {
  background: var(--eae-surface-alt);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: var(--eae-space-3);
  font-size: 13px;
  line-height: 1.7;
  word-break: break-word;
  margin: 0;
}

.report-body :deep(h1),
.report-body :deep(h2),
.report-body :deep(h3),
.report-body :deep(h4),
.report-body :deep(h5),
.report-body :deep(h6) {
  margin: 14px 0 8px;
  line-height: 1.4;
}

.report-body :deep(h1) {
  font-size: 18px;
}

.report-body :deep(h2) {
  font-size: 16px;
}

.report-body :deep(h3) {
  font-size: 14px;
}

.report-body :deep(p) {
  margin: 0 0 10px;
  white-space: pre-wrap;
}

.report-body :deep(ul),
.report-body :deep(ol) {
  margin: 0 0 10px;
  padding-left: 22px;
}

.report-body :deep(li) {
  margin-bottom: 4px;
}

.report-body :deep(blockquote) {
  margin: 0 0 10px;
  padding-left: 10px;
  border-left: 3px solid var(--eae-border);
  color: var(--eae-text-secondary);
  white-space: pre-wrap;
}

.report-body :deep(code) {
  background: var(--eae-surface);
  border: 1px solid var(--eae-border);
  border-radius: 3px;
  padding: 0 3px;
  font-family: Consolas, 'Courier New', monospace;
  font-size: 12px;
}

.report-body :deep(pre) {
  background: var(--eae-surface);
  border: 1px solid var(--eae-border);
  border-radius: var(--eae-radius-sm);
  padding: var(--eae-space-2);
  overflow-x: auto;
}

.report-body :deep(pre code) {
  border: 0;
  padding: 0;
  background: transparent;
}

.report-body :deep(hr) {
  border: 0;
  border-top: 1px solid var(--eae-border);
  margin: 12px 0;
}

.report-body :deep(a) {
  color: var(--eae-primary);
}

.download-link {
  color: var(--eae-primary);
  font-size: 13px;
  text-decoration: none;
  display: inline-block;
}

.download-link:hover {
  text-decoration: underline;
}
</style>
