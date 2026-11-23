import { test as base, expect, request, type APIRequestContext, type Page } from '@playwright/test'

// The compose stack's seed (engine/scripts/seed.py); override to point at another stack.
export const ADMIN = {
  email: process.env.E2E_ADMIN_EMAIL ?? 'admin@ferryman.dev',
  password: process.env.E2E_ADMIN_PASSWORD ?? 'password123',
}
export const MEMBER = {
  email: process.env.E2E_MEMBER_EMAIL ?? 'member@ferryman.dev',
  password: process.env.E2E_MEMBER_PASSWORD ?? 'member123',
}
// The demo database the seed fills: src.demo_customers, and an empty dst schema to write to.
export const DEMO_DB = {
  host: process.env.E2E_DEMO_HOST ?? 'demo-db',
  port: Number(process.env.E2E_DEMO_PORT ?? 5432),
  database: 'demo',
  user: 'postgres',
  password: process.env.E2E_DEMO_PASSWORD ?? 'demo',
}

// Every spec names what it creates uniquely, so specs share one stack without seeing each other.
export const uid = (prefix: string) =>
  `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 6)}`

// Signed out, every path shows the sign-in form and signing in stays on that path; there is no
// /login route.
export async function signIn(page: Page, who = ADMIN) {
  await page.goto('/')
  await page.getByLabel('Email').fill(who.email)
  await page.getByLabel('Password').fill(who.password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible()
}

// A signed-in API client for setting up what a spec isn't about. baseURL is the web app's.
// A connection saved from its form: the check dialog stays, saying so over its checks, until it is
// closed. Returns once it has been.
export async function closeSaved(page: Page, status = 'Every check passed. The connection is saved.') {
  const saved = page.getByRole('dialog', { name: 'Connection saved' })
  await expect(saved.getByRole('status')).toHaveText(status)
  await saved.getByRole('button', { name: 'Close' }).click()
}

export async function apiAs(baseURL: string, who = ADMIN) {
  const api = await request.newContext({
    baseURL: `${baseURL}/api/`,
    extraHTTPHeaders: { 'X-Requested-With': 'XMLHttpRequest' },
  })
  const login = await api.post('auth/login', { data: who })
  expect(login.status()).toBe(200)
  return api
}

export async function createConnection(
  api: APIRequestContext,
  role: 'source' | 'destination',
  schema: string,
) {
  const name = uid(`e2e-${role === 'source' ? 'src' : 'dst'}`)
  const response = await api.post('connections', {
    data: {
      name,
      roles: [role],
      connector: 'postgres',
      config: {
        host: DEMO_DB.host,
        port: DEMO_DB.port,
        dbname: DEMO_DB.database,
        user: DEMO_DB.user,
        password: DEMO_DB.password,
        schema,
        sslmode: 'disable',
      },
    },
  })
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()) as { id: string; name: string }
}

export async function createPipeline(api: APIRequestContext) {
  const source = await createConnection(api, 'source', 'src')
  const destination = await createConnection(api, 'destination', 'dst')
  const name = uid('e2e-pipeline')
  const response = await api.post('pipelines', {
    data: {
      name,
      source_connection_id: source.id,
      destination_connection_id: destination.id,
      stream: 'demo_customers',
      read_strategy: 'INCREMENTAL',
      read_config: { cursor_column: 'updated_at' },
      write_mode: 'MERGE',
      delete_strategy: 'IGNORE',
      primary_key_columns: ['id'],
      target_config: { table: name.replaceAll('-', '_') },
      schedule_type: 'MANUAL',
    },
  })
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()) as { id: string; name: string }
}

// A pipeline whose runs fail: made like any other, then its source is given a wrong password, so
// a run is refused when it connects (FAILED, and retried as the pipeline says).
export async function createFailingPipeline(
  api: APIRequestContext,
  retries: { max_retries: number; retry_delay_seconds?: number },
) {
  const source = await createConnection(api, 'source', 'src')
  const destination = await createConnection(api, 'destination', 'dst')
  const name = uid('e2e-failing')
  const created = await api.post('pipelines', {
    data: {
      name,
      source_connection_id: source.id,
      destination_connection_id: destination.id,
      stream: 'demo_customers',
      read_strategy: 'FULL_LOAD',
      write_mode: 'MERGE',
      delete_strategy: 'IGNORE',
      primary_key_columns: ['id'],
      target_config: { table: name.replaceAll('-', '_') },
      schedule_type: 'MANUAL',
      ...retries,
    },
  })
  expect(created.status(), await created.text()).toBe(201)
  const broken = await api.patch(`connections/${source.id}`, {
    data: {
      name: source.name,
      config: {
        host: DEMO_DB.host,
        port: DEMO_DB.port,
        dbname: DEMO_DB.database,
        user: DEMO_DB.user,
        password: 'not-the-password',
        schema: 'src',
        sslmode: 'disable',
      },
      confirmed_restarts: [],
    },
  })
  expect(broken.status(), await broken.text()).toBe(200)
  return (await created.json()) as { id: string; name: string }
}

// Every spec fails on an uncaught page error, a 5xx from the API, or anything the web image's
// content security policy refused (#302: a refused style or script is only a console message,
// and the page carries on without it), whatever it asserts itself.
export const test = base.extend<{ failOnErrors: void }>({
  failOnErrors: [
    async ({ page }, use) => {
      const problems: string[] = []
      page.on('pageerror', (error) => problems.push(`page error: ${error.message}`))
      page.on('console', (message) => {
        if (/Content Security Policy/i.test(message.text())) problems.push(`policy: ${message.text()}`)
      })
      page.on('response', (response) => {
        if (response.url().includes('/api/') && response.status() >= 500)
          problems.push(`${response.status()} from ${response.request().method()} ${response.url()}`)
      })
      await use()
      expect(problems).toEqual([])
    },
    { auto: true },
  ],
})

export { expect }
