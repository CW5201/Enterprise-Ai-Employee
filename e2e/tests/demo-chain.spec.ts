import { expect, test } from '@playwright/test'
import type { Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'

/**
 * Phase 7.3C - the one demo chain the product promises.
 *
 *   1. admin signs in
 *   2. a task runs over SSE and produces an answer
 *   3. the weekly-report workflow pauses on the high-risk e-mail step
 *   4. a *second* identity (approver) decides the approval (four eyes)
 *   5. admin resumes the run and it finishes
 *   6. the task trace is readable
 *   7. the stored report downloads as non-empty Markdown with no raw PII
 *
 * The stack comes from `docker/docker-compose.yml` +
 * `docker/docker-compose.e2e.yml` (auth required, skills/workflows enabled,
 * PostgreSQL-backed stores).  Credentials come from the environment so the
 * same spec runs locally and in CI with different test passwords.
 */

// display is the seed's display_name, which is what the header renders.
const ADMIN = {
  username: process.env.EAE_E2E_ADMIN_USERNAME || 'demo-admin',
  password: process.env.EAE_E2E_ADMIN_PASSWORD || 'e2e-admin-pass',
  display: 'Administrator',
}

const APPROVER = {
  username: process.env.EAE_E2E_APPROVER_USERNAME || 'demo-approver',
  password: process.env.EAE_E2E_APPROVER_PASSWORD || 'e2e-approver-pass',
  display: 'Demo Approver',
}

const TASK_QUESTION = '出差住宿标准和报销流程有哪些规定？'
const WORKFLOW_KEY = 'weekly_report_flow'
const RECIPIENT = 'ops@example.com'

async function login(
  page: Page,
  user: { username: string; password: string; display: string },
) {
  await page.goto('/login')
  await expect(page.getByTestId('login-username')).toBeVisible()
  // Element Plus forwards data-testid to the inner <input>, so fill it directly.
  await page.getByTestId('login-username').fill(user.username)
  await page.getByTestId('login-password').fill(user.password)
  await page.getByTestId('login-submit').click()
  await expect(page).toHaveURL(/\/dashboard/, { timeout: 30_000 })
  await expect(page.getByTestId('header-user')).toContainText(user.display)
}

async function logout(page: Page) {
  // The drawer / dialogs are page-local; land on a clean route first.
  await page.goto('/dashboard')
  await page.getByTestId('header-user').click()
  await page.getByText('退出登录').click()
  await expect(page).toHaveURL(/\/login/, { timeout: 30_000 })
}

/** Approve every pending weekly-report request, tolerating a retried run. */
async function approvePending(page: Page) {
  let decided = 0
  for (let attempt = 0; attempt < 5; attempt += 1) {
    const pending = page
      .locator('tr')
      .filter({ hasText: 'weekly_report' })
      .filter({ hasText: '待审批' })
      .first()
    if ((await pending.count()) === 0) break

    // The payload is redacted before it is queued (Phase 6.3): the recipient
    // e-mail must be masked, not echoed back to the approver.
    const expand = pending.locator('.el-table__expand-icon').first()
    if (await expand.count()) {
      await expand.click()
    }
    await expect(page.getByText('[EMAIL_REDACTED]').first()).toBeVisible()

    await pending.getByRole('button', { name: '通过' }).click()
    await page.getByTestId('decision-confirm').click()
    await expect(page.getByTestId('decision-confirm')).toBeHidden({
      timeout: 30_000,
    })
    decided += 1
  }
  expect(decided).toBeGreaterThan(0)
}

test('one-command demo: task -> approval -> resume -> trace -> report', async ({
  page,
}) => {
  let traceUrl = ''

  await test.step('1. admin signs in', async () => {
    await login(page, ADMIN)
    // required mode never shows the open-demo tag.
    await expect(page.getByText('演示模式')).toHaveCount(0)
  })

  await test.step('2. a task runs over SSE', async () => {
    await page.goto('/tasks')
    await page.getByTestId('task-question').fill(TASK_QUESTION)
    await page.getByTestId('task-submit').click()

    const answer = page.getByTestId('task-answer')
    await expect(answer).toBeVisible({ timeout: 90_000 })
    await expect(answer).not.toHaveText('（无回答）')
    const text = (await answer.textContent())?.trim() ?? ''
    expect(text.length).toBeGreaterThan(0)

    await page.getByTestId('task-trace').click()
    await expect(page).toHaveURL(/\/trace\?request_id=/)
    traceUrl = page.url()
  })

  await test.step('3. weekly report pauses for approval', async () => {
    await page.goto('/workflows')
    const start = page.getByTestId(`workflow-start-${WORKFLOW_KEY}`)
    await expect(start).toBeVisible({ timeout: 30_000 })
    await start.click()

    await page.getByTestId('workflow-inputs').fill(
      JSON.stringify({
        question: '本周销售周报',
        send_email: true,
        recipient: RECIPIENT,
      }),
    )
    await page.getByTestId('workflow-submit').click()

    await expect(page.getByText('等待审批').first()).toBeVisible({
      timeout: 90_000,
    })
  })

  await test.step('4. a second identity approves (four eyes)', async () => {
    await logout(page)
    await login(page, APPROVER)
    await page.goto('/approvals')
    await expect(page.getByTestId('approvals-table')).toBeVisible({
      timeout: 30_000,
    })
    await approvePending(page)
  })

  await test.step('5. admin resumes and the run succeeds', async () => {
    await logout(page)
    await login(page, ADMIN)
    await page.goto('/workflows')

    const resume = page.getByRole('button', { name: '恢复' }).first()
    await expect(resume).toBeVisible({ timeout: 45_000 })
    await resume.click()
    await expect(page.getByText('已完成').first()).toBeVisible({
      timeout: 90_000,
    })
  })

  await test.step('6. the task trace is readable', async () => {
    expect(traceUrl).not.toBe('')
    await page.goto(traceUrl)
    await expect(page.getByTestId('trace-summary')).toBeVisible({
      timeout: 30_000,
    })
    await expect(page.getByText(/Trace 加载失败/)).toHaveCount(0)
  })

  await test.step('7. the report downloads as redacted Markdown', async () => {
    await page.goto('/reports')
    const downloadButton = page.getByRole('button', { name: '下载' }).first()
    await expect(downloadButton).toBeVisible({ timeout: 30_000 })

    const [download] = await Promise.all([
      page.waitForEvent('download'),
      downloadButton.click(),
    ])
    const path = await download.path()
    expect(path).toBeTruthy()
    const markdown = await readFile(path as string, 'utf-8')

    expect(markdown.length).toBeGreaterThan(0)
    expect(markdown).toMatch(/^#\s/m)
    // The same policy that masks the approval payload masks the report body.
    expect(markdown).not.toMatch(
      /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}/,
    )
  })
})
