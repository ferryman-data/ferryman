import { defineConfig, devices } from '@playwright/test'

// The guide's screenshots (docs/site/screenshots/), taken from a fresh stack at E2E_BASE_URL by
// e2e/docs/screenshots.spec.ts. Not a test suite: CI never runs it. `npm run screenshots`.
export default defineConfig({
  testDir: './e2e/docs',
  workers: 1,
  retries: 0,
  // It runs pipelines and waits for each run to finish.
  timeout: 600_000,
  expect: { timeout: 60_000 },
  reporter: 'list',
  use: {
    ...devices['Desktop Chrome'],
    baseURL: process.env.E2E_BASE_URL ?? 'http://localhost:5180',
    viewport: { width: 1280, height: 800 },
    // 1280px wide: the guide shows them about 690px wide, so 1x is still sharp on a 2x screen.
    deviceScaleFactor: 1,
    colorScheme: 'dark',
  },
})
