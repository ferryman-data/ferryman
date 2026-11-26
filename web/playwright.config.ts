import { defineConfig, devices } from '@playwright/test'

// End-to-end specs against a running stack: docker-compose.e2e.yml in CI (the production web
// image in front of the real API, worker and scheduler), or any stack at E2E_BASE_URL.
export default defineConfig({
  testDir: './e2e',
  // The guide's screenshots: playwright.screenshots.config.ts.
  testIgnore: ['docs/**'],
  // One worker: every spec shares the stack's one scheduler and worker, so runs queue in order.
  workers: 1,
  fullyParallel: false,
  // No retries: a spec that passes on a second try has a cause, and this repo fixes causes.
  retries: 0,
  forbidOnly: Boolean(process.env.CI),
  timeout: 90_000,
  expect: { timeout: 10_000 },
  reporter: process.env.CI ? [['list'], ['html', { open: 'never' }]] : 'list',
  use: {
    baseURL: process.env.E2E_BASE_URL ?? 'http://localhost:5180',
    // The app opens in the system's theme, and Playwright's is light unless told: the specs ran
    // on the dark theme before the app asked, and still do.
    colorScheme: 'dark',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [{ name: 'chromium', use: { ...devices['Desktop Chrome'] } }],
})
