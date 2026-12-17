import { defineConfig, devices } from '@playwright/test'

/**
 * Phase 7.3C Playwright configuration.
 *
 * The suite drives the *deployed* stack (nginx + FastAPI + PostgreSQL), so it
 * has no `webServer` block: `docker compose up` is the harness.  Point
 * `EAE_E2E_BASE_URL` at another origin if the ports were remapped.
 *
 * The demo is a chain (login -> task -> workflow -> approval -> resume ->
 * trace -> report), so it runs single-worker on purpose.  CI keeps one worker
 * and one retry; a local run has no retry so a flake is visible immediately.
 */

const isCI = Boolean(process.env.CI)

export default defineConfig({
  testDir: './tests',
  fullyParallel: false,
  workers: 1,
  retries: isCI ? 1 : 0,
  timeout: 180_000,
  expect: { timeout: 20_000 },
  forbidOnly: isCI,
  reporter: [
    ['list'],
    ['html', { open: 'never', outputFolder: 'playwright-report' }],
  ],
  outputDir: 'test-results',
  use: {
    baseURL: process.env.EAE_E2E_BASE_URL || 'http://localhost:5173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'retain-on-failure',
    acceptDownloads: true,
    actionTimeout: 20_000,
    navigationTimeout: 45_000,
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'] },
    },
  ],
})
