import { apiAs, createConnection, expect, signIn, test, uid } from './fixtures'

test('a pipeline that leaves a column out copies the rest, and its edit form shows the choice', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const source = await createConnection(api, 'source', 'src')
  const destination = await createConnection(api, 'destination', 'dst')
  const name = uid('e2e-columns')
  const table = name.replaceAll('-', '_')

  await signIn(page)
  await page.goto('/pipelines/new')
  await page.getByRole('combobox', { name: 'Source connection' }).click()
  await page.getByRole('option', { name: source.name }).click()
  await page.getByRole('combobox', { name: 'Table / stream' }).click()
  await page.getByRole('option', { name: 'demo_customers' }).click()
  await page.getByRole('combobox', { name: /^Destination connection/ }).click()
  await page.getByRole('option', { name: destination.name }).click()
  await page.getByRole('textbox', { name: 'Table' }).fill(table)
  await page.getByRole('button', { name: 'Next' }).click()

  // Columns & key: the key is always copied; name is left out.
  await expect(page.getByRole('heading', { level: 2, name: 'Columns & key' })).toBeVisible()
  await expect(page.getByRole('checkbox', { name: 'copy id' })).toBeDisabled()
  await page.getByRole('checkbox', { name: 'copy name' }).uncheck()
  await expect(page.getByText('2 of 3 columns are copied')).toBeVisible()
  await page.getByRole('button', { name: 'Next' }).click()

  await expect(page.getByRole('heading', { level: 2, name: 'Behavior' })).toBeVisible()
  await page.getByRole('button', { name: 'Next' }).click()

  await expect(page.getByRole('heading', { level: 2, name: 'Schedule & review' })).toBeVisible()
  await expect(page.getByText('id, updated_at', { exact: true })).toBeVisible()
  await page.getByRole('radio', { name: /^Manual/ }).check()
  await page.getByRole('textbox', { name: 'Pipeline name' }).fill(name)
  await expect(page.getByText('Pre-flight passed')).toBeVisible()
  await page.getByRole('button', { name: 'Create pipeline' }).click()

  await expect(page.getByRole('heading', { level: 1, name: 'Pipelines' })).toBeVisible()
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: new RegExp(name) })).toBeVisible()
  await page.getByRole('button', { name: 'Run now', exact: true }).click()
  const run = page.getByRole('row').filter({ hasText: 'Succeeded' }).first()
  await expect(run).toBeVisible({ timeout: 60_000 })
  expect(Number(await run.locator('[data-label="Extract"]').innerText())).toBeGreaterThan(0)

  // The edit form shows what the pipeline copies.
  await page.goto(page.url().replace(/\/?$/, '/edit'))
  await expect(page.getByRole('checkbox', { name: 'copy updated_at' })).toBeChecked()
  await expect(page.getByRole('checkbox', { name: 'copy name' })).not.toBeChecked()
})
