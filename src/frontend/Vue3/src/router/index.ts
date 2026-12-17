import { createRouter, createWebHistory } from 'vue-router'

import AppLayout from '@/layouts/AppLayout.vue'
import DashboardView from '@/views/dashboard/DashboardView.vue'
import TasksView from '@/views/tasks/TasksView.vue'
import AnalyticsView from '@/views/analytics/AnalyticsView.vue'
import KnowledgeView from '@/views/knowledge/KnowledgeView.vue'
import GraphView from '@/views/graph/GraphView.vue'
import ReportsView from '@/views/reports/ReportsView.vue'
import EvaluationView from '@/views/evaluation/EvaluationView.vue'
import SettingsView from '@/views/settings/SettingsView.vue'
import ToolsView from '@/views/tools/ToolsView.vue'
import SkillsView from '@/views/skills/SkillsView.vue'
import ApprovalsView from '@/views/approvals/ApprovalsView.vue'
import TraceView from '@/views/trace/TraceView.vue'
import WorkflowsView from '@/views/workflows/WorkflowsView.vue'
import WorkflowDesignerView from '@/views/workflows/WorkflowDesignerView.vue'
import LoginView from '@/views/auth/LoginView.vue'
import { useAuthStore } from '@/stores/auth'

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    {
      // Phase 7.3: the login page lives outside AppLayout so the sidebar /
      // header never render before a session exists.
      path: '/login',
      name: 'login',
      component: LoginView,
      meta: { title: '登录', public: true },
    },
    {
      path: '/',
      component: AppLayout,
      redirect: '/dashboard',
      children: [
        {
          path: 'dashboard',
          name: 'dashboard',
          component: DashboardView,
          meta: { title: '工作台' },
        },
        {
          path: 'tasks',
          name: 'tasks',
          component: TasksView,
          meta: { title: 'AI 任务' },
        },
        {
          path: 'analytics',
          name: 'analytics',
          component: AnalyticsView,
          meta: { title: '数据分析' },
        },
        {
          path: 'knowledge',
          name: 'knowledge',
          component: KnowledgeView,
          meta: { title: '企业知识' },
        },
        {
          path: 'graph',
          name: 'graph',
          component: GraphView,
          meta: { title: '知识图谱' },
        },
        {
          path: 'reports',
          name: 'reports',
          component: ReportsView,
          meta: { title: '报告中心' },
        },
        {
          path: 'tools',
          name: 'tools',
          component: ToolsView,
          meta: { title: 'MCP 工具中心' },
        },
        {
          path: 'skills',
          name: 'skills',
          component: SkillsView,
          meta: { title: 'Skill 中心' },
        },
        {
          path: 'approvals',
          name: 'approvals',
          component: ApprovalsView,
          meta: { title: '审批中心' },
        },
        {
          path: 'workflows',
          name: 'workflows',
          component: WorkflowsView,
          meta: { title: '任务中心' },
        },
        {
          path: 'workflows/designer',
          name: 'workflow-designer',
          component: WorkflowDesignerView,
          meta: { title: '工作流设计' },
        },
        {
          path: 'trace',
          name: 'trace',
          component: TraceView,
          meta: { title: 'Agent Trace' },
        },
        {
          path: 'evaluation',
          name: 'evaluation',
          component: EvaluationView,
          meta: { title: '实验评测' },
        },
        {
          path: 'settings',
          name: 'settings',
          component: SettingsView,
          meta: { title: '系统设置' },
        },
      ],
    },
  ],
})

/**
 * Phase 7.3 guard.
 *
 * `EAE_AUTH_MODE=off` must keep the old behaviour: `bootstrap()` leaves
 * `required` false, so every route renders exactly as before.  Only when the
 * API reports `required` does an anonymous visitor get bounced to /login, and
 * `?redirect=` brings them back to the page they wanted.
 */
router.beforeEach(async (to) => {
  if (to.meta?.public) return true

  const auth = useAuthStore()
  await auth.bootstrap()

  if (auth.required && !auth.authenticated) {
    return { name: 'login', query: { redirect: to.fullPath } }
  }
  return true
})

router.afterEach((to) => {
  const title = to.meta?.title as string | undefined
  document.title = title ? `${title} · Enterprise AI Employee` : 'Enterprise AI Employee'
})

export default router
