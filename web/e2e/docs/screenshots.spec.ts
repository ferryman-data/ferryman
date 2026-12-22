import { fileURLToPath } from 'node:url'
import type { APIRequestContext, Page } from '@playwright/test'
import { apiAs, DEMO_DB, expect, signIn, test } from '../fixtures'

// The guide's screenshots, from a real stack: the data is made through the API and the runs are
// real runs. Its names are fixed, so it needs a fresh stack (docker compose down -v first).
const OUT = fileURLToPath(new URL('../../../docs/site/screenshots/', import.meta.url))

// Rows in the table made for the charts: a full load of them takes the stack over five seconds.
const SHIPMENTS = 1_500_000

async function shoot(page: Page, name: string, whole = false) {
  // Nothing mid-animation or still loading in the picture.
  await expect(page.getByText(/^Loading/)).toHaveCount(0)
  // No hover and no focus ring.
  await page.mouse.move(0, 0)
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
  // A long page is taken in a viewport as tall as it, not as a fullPage capture, which leaves
  // the sidebar (as tall as the viewport) short of the page.
  const viewport = page.viewportSize()!
  if (whole) {
    const height = await page.evaluate(() => document.documentElement.scrollHeight)
    await page.setViewportSize({ width: viewport.width, height: Math.max(height, viewport.height) })
  }
  await page.screenshot({ path: `${OUT}${name}.png`, animations: 'disabled' })
  await page.setViewportSize(viewport)
}

async function created(response: Awaited<ReturnType<APIRequestContext['post']>>) {
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()) as { id: string }
}

async function connection(
  api: APIRequestContext,
  name: string,
  role: 'source' | 'destination',
  schema: string,
  password = DEMO_DB.password,
) {
  return created(
    await api.post('connections', {
      data: {
        name,
        roles: [role],
        connector: 'postgres',
        config: {
          host: DEMO_DB.host,
          port: DEMO_DB.port,
          dbname: DEMO_DB.database,
          user: DEMO_DB.user,
          password,
          schema,
          sslmode: 'disable',
        },
      },
    }),
  )
}

// Runs SQL on a connection's server, by a job's SQL step: the API is the only way in. The job is
// deleted once it has run.
async function sql(api: APIRequestContext, connectionId: string, name: string, statement: string) {
  const job = await created(
    await api.post('jobs', {
      data: { name, steps: [{ kind: 'SQL', name, connection_id: connectionId, statement }] },
    }),
  )
  const running = await created(await api.post(`jobs/${job.id}/runs`))
  await expect
    .poll(async () => (await (await api.get(`job-runs/${running.id}`)).json()).status, { timeout: 120_000 })
    .toBe('SUCCEEDED')
  expect((await api.delete(`jobs/${job.id}`)).ok()).toBe(true)
}

// Runs a pipeline now and waits for the run to end.
async function run(api: APIRequestContext, pipeline: string, ends = 'SUCCEEDED') {
  const { id } = await created(await api.post(`pipelines/${pipeline}/runs`))
  await expect
    .poll(async () => {
      const page = await (await api.get(`pipelines/${pipeline}/runs`)).json()
      return page.items.find((r: { id: string }) => r.id === id)?.status
    })
    .toBe(ends)
}

test('the guide screenshots', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  const existing = await (await api.get('connections')).json()
  expect(existing, 'needs a fresh stack: docker compose down -v, then up again').toEqual([])

  const source = await connection(api, 'Demo database', 'source', 'src')
  const warehouse = await connection(api, 'Warehouse', 'destination', 'dst')
  const archive = await connection(api, 'Archive', 'destination', 'dst', 'not-the-password')
  expect((await api.patch('organization', { data: { name: 'Contoso' } })).ok()).toBe(true)

  await page.goto('/')
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
  await shoot(page, 'sign-in')
  await signIn(page)

  // The wizard, step by step, before any pipeline takes its table; never created.
  await page.goto('/pipelines/new')
  await page.getByRole('combobox', { name: 'Source connection' }).click()
  await page.getByRole('option', { name: 'Demo database' }).click()
  await page.getByRole('combobox', { name: 'Table / stream' }).click()
  await page.getByRole('option', { name: 'demo_customers' }).click()
  await page.getByRole('combobox', { name: /^Destination connection/ }).click()
  await page.getByRole('option', { name: 'Warehouse' }).click()
  await page.getByRole('textbox', { name: 'Table' }).fill('customers')
  await shoot(page, 'wizard-route', true)
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByRole('heading', { level: 2, name: 'Columns & key' })).toBeVisible()
  await shoot(page, 'wizard-key', true)
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByRole('heading', { level: 2, name: 'Behavior' })).toBeVisible()
  await shoot(page, 'wizard-behavior', true)
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByRole('heading', { level: 2, name: 'Schedule & review' })).toBeVisible()
  await page.getByRole('textbox', { name: 'Pipeline name' }).fill('Customers to warehouse')
  await expect(page.getByText('Pre-flight passed')).toBeVisible()
  await shoot(page, 'wizard-schedule', true)
  await page.getByRole('button', { name: 'Cancel' }).click()

  // Each pipeline reads its own table: the wizard offers a table to one pipeline per source.
  const pipeline = (name: string, stream: string, behavior: object, destination = warehouse.id) =>
    api.post('pipelines', {
      data: {
        name,
        source_connection_id: source.id,
        destination_connection_id: destination,
        stream,
        primary_key_columns: ['id'],
        target_config: { table: stream.replace('demo_', '') },
        delete_strategy: 'IGNORE',
        schedule_type: 'MANUAL',
        ...behavior,
      },
    })
  const orders = await created(
    await pipeline('Orders to warehouse', 'demo_orders', {
      read_strategy: 'INCREMENTAL',
      read_config: { cursor_column: 'updated_at' },
      write_mode: 'MERGE',
    }),
  )
  const products = await created(
    await pipeline('Product catalog', 'demo_products', {
      read_strategy: 'FULL_LOAD',
      write_mode: 'REPLACE',
      delete_strategy: 'HARD_DELETE',
    }),
  )
  const customers = await created(
    await pipeline(
      'Customers to archive',
      'demo_customers',
      // No retries: its one run fails for good, so Data flow shows it Failed whenever it is shot.
      // With retries it was Failed for two seconds at a time, between a failure and its requeue.
      { read_strategy: 'FULL_LOAD', write_mode: 'MERGE', max_retries: 0 },
      archive.id,
    ),
  )
  // A table large enough that a full load of it works for longer than the five seconds a run
  // needs to be rated: the demo's own tables are read in well under one.
  await sql(
    api,
    warehouse.id,
    'Make shipments',
    'CREATE TABLE src.demo_shipments AS ' +
      "SELECT n AS id, mod(n, 5000) + 1 AS order_id, 'Carrier ' || mod(n, 7) AS carrier, " +
      'md5(n::text) AS tracking_code, round((mod(n * 37, 9000) / 100.0 + 1)::numeric, 2) AS weight_kg, ' +
      "timestamptz '2026-01-01' + n * interval '1 second' AS shipped_at " +
      `FROM generate_series(1, ${SHIPMENTS}) n; ` +
      'ALTER TABLE src.demo_shipments ADD PRIMARY KEY (id)',
  )
  const shipments = await created(
    await pipeline('Shipments to warehouse', 'demo_shipments', {
      read_strategy: 'FULL_LOAD',
      write_mode: 'MERGE',
    }),
  )
  // A history for the charts (enough rated runs for a trend), a paused pipeline, and a run that
  // fails.
  for (let i = 0; i < 7; i++) await run(api, shipments.id)
  // The orders table changes twice between runs, for the schema history: a new column, then a
  // wider one and another new one. Rows are touched each time, so the run after has rows to read.
  for (let i = 0; i < 4; i++) await run(api, orders.id)
  await sql(
    api,
    warehouse.id,
    'Add a status',
    'ALTER TABLE src.demo_orders ADD COLUMN status text; ' +
      "UPDATE src.demo_orders SET status = 'shipped', updated_at = now() WHERE id <= 60",
  )
  await run(api, orders.id)
  await sql(
    api,
    warehouse.id,
    'Widen the total',
    'ALTER TABLE src.demo_orders ALTER COLUMN total TYPE numeric(12,2), ADD COLUMN shipped_at timestamptz; ' +
      'UPDATE src.demo_orders SET shipped_at = now(), updated_at = now() WHERE id <= 60',
  )
  await run(api, orders.id)
  // Scheduled only now, so the scheduler's first run doesn't race the ones above.
  const scheduled = await api.patch(`pipelines/${orders.id}`, {
    data: { schedule_type: 'FIXED_INTERVAL', schedule_config: { interval_seconds: 3600 } },
  })
  expect(scheduled.ok(), await scheduled.text()).toBe(true)
  for (let i = 0; i < 2; i++) await run(api, products.id)
  expect((await api.post(`pipelines/${products.id}/pause`)).ok()).toBe(true)
  await run(api, customers.id, 'FAILED')

  await created(
    await api.post('alerts/channels', {
      data: { name: 'Data team', url: 'https://hooks.example.com/ferryman', format: 'slack' },
    }),
  )
  await created(
    await api.post('roles', {
      data: {
        name: 'Analyst',
        description: 'Sees pipelines and their runs, and runs them.',
        permissions: ['pipelines:view', 'pipelines:operate', 'runs:view', 'connections:view'],
      },
    }),
  )
  await created(
    await api.post('api-keys', {
      data: { name: 'Nightly reports', permissions: ['pipelines:view', 'runs:view'], expires_in_days: 90 },
    }),
  )
  await created(
    await api.post('cloud-credentials', {
      data: {
        name: 'Contoso data platform',
        provider: 'azure',
        settings: {
          directory_id: 'contoso.onmicrosoft.com',
          client_id: '7d1c3a52-58e4-4b8f-9a26-3f0e1c9b2d47',
        },
        secret: 'not-a-real-secret',
      },
    }),
  )

  await page.goto('/')
  await expect(page.getByRole('link', { name: 'Customers to archive' }).first()).toBeVisible()
  await shoot(page, 'overview')
  await page.goto('/pipelines')
  await expect(page.getByRole('link', { name: 'Customers to archive' })).toBeVisible()
  await shoot(page, 'pipelines')
  await page.goto(`/pipelines/${orders.id}`)
  await expect(page.getByRole('heading', { level: 1, name: /Orders to warehouse/ })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: 'Succeeded' })).toHaveCount(6)
  await shoot(page, 'pipeline-detail', true)
  await page.goto(`/pipelines/${orders.id}?view=schema`)
  await expect(page.getByRole('heading', { level: 2, name: 'Schema history' })).toBeVisible()
  await expect(page.getByText('Pipeline created')).toBeVisible()
  await shoot(page, 'pipeline-schema', true)
  await page.goto(`/pipelines/${shipments.id}?view=charts`)
  await expect(page.getByRole('heading', { level: 2, name: 'Last 7 successful runs' })).toBeVisible()
  await expect(page.getByRole('heading', { level: 2, name: 'Rows per run' })).toBeVisible()
  await expect(page.getByText(/^Latest: .* Trend: /)).toBeVisible()
  await shoot(page, 'pipeline-charts', true)

  await page.goto('/connections')
  await expect(page.getByRole('link', { name: 'Archive', exact: true })).toBeVisible()
  await shoot(page, 'connections')
  await page.goto('/connections/new')
  await expect(page.getByRole('button', { name: /PostgreSQL/ })).toBeVisible()
  await shoot(page, 'connection-new')
  await page.getByRole('button', { name: /PostgreSQL/ }).click()
  await expect(page.getByRole('textbox', { name: 'Host' })).toBeVisible()
  await shoot(page, 'connection-postgres', true)
  await page.goto('/connections/new')
  await page.getByRole('button', { name: /Azure Blob Storage/ }).click()
  await expect(page.getByRole('textbox', { name: 'Storage account' })).toBeVisible()
  await shoot(page, 'connection-blob', true)

  await page.goto('/runs')
  await page.getByRole('button', { name: 'Failed' }).first().click()
  await expect(page.locator('.row-detail')).toBeVisible()
  await shoot(page, 'runs')

  // The Catalog, down to a table a pipeline writes.
  await page.goto('/catalog')
  const tree = page.getByRole('navigation', { name: 'Destinations' })
  await tree.getByRole('button', { name: 'Warehouse', exact: true }).click()
  await tree.getByRole('button', { name: 'dst', exact: true }).click()
  await tree.getByRole('button', { name: 'orders', exact: true }).click()
  await expect(page.getByRole('region', { name: 'Details' }).getByText('Last run')).toBeVisible()
  await shoot(page, 'catalog', true)

  // Data flow: the demo database's tables, the pipelines reading them and the tables they write.
  await page.goto('/flow')
  await page.getByRole('button', { name: /^Demo database: / }).click()
  const flowing = page.getByRole('list', { name: 'Pipelines' })
  await expect(async () => {
    await page.reload()
    await expect(flowing.getByRole('listitem').filter({ hasText: 'Customers to archive' })).toContainText(
      'Failed',
      { timeout: 2_000 },
    )
  }).toPass({ timeout: 120_000 })
  await shoot(page, 'data-flow')

  for (const [path, heading, name] of [
    ['/admin/alerts', 'Alerts', 'alerts'],
    ['/admin/users', 'Users', 'users'],
    ['/admin/roles', 'Roles', 'roles'],
    ['/admin/api-keys', 'API keys', 'api-keys'],
    ['/admin/audit', 'Audit log', 'audit'],
    ['/admin/processes', 'Processes', 'processes'],
    ['/admin/organization', 'Organization', 'organization'],
  ]) {
    await page.goto(path)
    await expect(page.getByRole('heading', { level: 1, name: heading })).toBeVisible()
    // Asked for apart from the page's own answer, and drawn once it arrives.
    if (name === 'processes')
      await expect(page.getByRole('heading', { level: 2, name: 'Queue wait' })).toBeVisible()
    await shoot(page, name, name === 'processes')
  }
  await page.goto('/admin/roles')
  await page.getByRole('link', { name: 'Analyst' }).click()
  await expect(page.getByRole('textbox', { name: 'Name' })).toHaveValue('Analyst')
  await shoot(page, 'role-edit', true)
  await page.goto('/admin/api-keys/new')
  await expect(page.getByRole('textbox', { name: 'Name' })).toBeVisible()
  await shoot(page, 'api-key-new', true)
  await page.goto('/admin/organization/cloud-credentials/new')
  await expect(page.getByRole('heading', { level: 1 })).toBeVisible()
  await shoot(page, 'cloud-credential-new', true)
})
