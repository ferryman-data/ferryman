import { apiAs, createConnection, expect, signIn, test, uid } from './fixtures'

test('a pipeline built in the wizard runs and copies the table', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  const source = await createConnection(api, 'source', 'src')
  const destination = await createConnection(api, 'destination', 'dst')
  const name = uid('e2e-wizard')
  // Every spec's destination is the same database, so each writes its own table.
  const table = name.replaceAll('-', '_')

  await signIn(page)
  await page.goto('/pipelines/new')

  // Route
  await page.getByRole('combobox', { name: 'Source connection' }).click()
  await page.getByRole('option', { name: source.name }).click()
  await page.getByRole('combobox', { name: 'Table / stream' }).click()
  await page.getByRole('option', { name: 'demo_customers' }).click()
  await page.getByRole('combobox', { name: /^Destination connection/ }).click()
  await page.getByRole('option', { name: destination.name }).click()
  await page.getByRole('textbox', { name: 'Table' }).fill(table)
  await page.getByRole('button', { name: 'Next' }).click()

  // Columns & key: the key taken from the source's own primary key.
  await expect(page.getByRole('heading', { level: 2, name: 'Columns & key' })).toBeVisible()
  await expect(page.getByRole('checkbox', { name: 'use id in primary key' })).toBeChecked()
  await page.getByRole('button', { name: 'Next' }).click()

  // Behavior: the defaults.
  await expect(page.getByRole('heading', { level: 2, name: 'Behavior' })).toBeVisible()
  await expect(page.getByRole('radio', { name: /^Full load/ })).toBeChecked()
  await page.getByRole('button', { name: 'Next' }).click()

  // Schedule & review
  await expect(page.getByRole('heading', { level: 2, name: 'Schedule & review' })).toBeVisible()
  await page.getByRole('radio', { name: /^Manual/ }).check()
  await page.getByRole('textbox', { name: 'Pipeline name' }).fill(name)
  await expect(page.getByText('Pre-flight passed')).toBeVisible()
  await page.getByRole('button', { name: 'Create pipeline' }).click()

  // Create lands on the list, where the new pipeline has its own row.
  await expect(page.getByRole('heading', { level: 1, name: 'Pipelines' })).toBeVisible()
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: new RegExp(name) })).toBeVisible()
  await page.getByRole('button', { name: 'Run now', exact: true }).click()

  // The page polls while the run is in flight; the run reads and writes every source row.
  const run = page.getByRole('row').filter({ hasText: 'Succeeded' }).first()
  await expect(run).toBeVisible({ timeout: 60_000 })
  const extracted = Number(await run.locator('[data-label="Extract"]').innerText())
  const written = Number(await run.locator('[data-label="Write"]').innerText())
  expect(extracted).toBeGreaterThan(0)
  expect(written).toBe(extracted)
})
