import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

// A connection paused for a maintenance window (#484): nothing runs through it, its pipelines keep
// their own status, and a run asked for after it is resumed goes through.
test('pausing a connection holds its pipeline, and resuming lets it run', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  const pipeline = await createPipeline(api)
  const made = await (await api.get(`pipelines/${pipeline.id}`)).json()
  const source = made.source_connection_name as string
  await signIn(page)

  await page.goto(`/connections?name=${encodeURIComponent(source)}`)
  await page.getByRole('button', { name: `Pause ${source}` }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toContainText(`Nothing will run through ${source} until it is resumed`)
  await dialog.getByRole('button', { name: 'Pause connection' }).click()
  await expect(page.getByRole('row').filter({ hasText: source })).toContainText('Paused')

  // The pipeline is still Active itself, shown as paused by its connection, and can't be run.
  await page.goto(`/pipelines/${pipeline.id}`)
  await expect(page.getByText('Paused', { exact: true })).toBeVisible()
  await expect(page.getByText(`by ${source}`)).toBeVisible()
  const runNow = page.getByRole('button', { name: 'Run now' })
  await expect(runNow).toHaveAttribute('aria-disabled', 'true')
  const refused = await api.post(`pipelines/${pipeline.id}/runs`)
  expect(refused.status()).toBe(409)
  expect((await refused.json()).detail).toContain(`${source} is paused`)
  expect((await (await api.get(`pipelines/${pipeline.id}`)).json()).status).toBe('ACTIVE')

  await page.goto(`/connections?name=${encodeURIComponent(source)}`)
  await page.getByRole('button', { name: `Resume ${source}` }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Resume connection' }).click()
  await expect(page.getByRole('row').filter({ hasText: source })).not.toContainText('Paused')

  await page.goto(`/pipelines/${pipeline.id}`)
  await page.getByRole('button', { name: 'Run now' }).click()
  await expect(page.getByText('Succeeded').first()).toBeVisible({ timeout: 60_000 })
})

test('a disabled connection takes no new pipeline until it is enabled', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  const pipeline = await createPipeline(api)
  const made = await (await api.get(`pipelines/${pipeline.id}`)).json()
  const destination = made.destination_connection_name as string
  expect((await api.post(`connections/${made.destination_connection_id}/disable`)).ok()).toBe(true)

  const refused = await api.post('pipelines', {
    data: {
      name: `${pipeline.name}-2`,
      source_connection_id: made.source_connection_id,
      destination_connection_id: made.destination_connection_id,
      stream: 'demo_customers',
      read_strategy: 'FULL_LOAD',
      write_mode: 'MERGE',
      delete_strategy: 'IGNORE',
      primary_key_columns: ['id'],
      target_config: { table: 'never_made' },
      schedule_type: 'MANUAL',
    },
  })
  expect(refused.status()).toBe(409)
  expect((await refused.json()).detail).toBe(
    `${destination} is disabled: no pipeline can be created on it until it is enabled.`,
  )

  await signIn(page)
  await page.goto(`/connections?name=${encodeURIComponent(destination)}`)
  await expect(page.getByRole('row').filter({ hasText: destination })).toContainText('Disabled')
  await expect(page.getByRole('button', { name: `Pause ${destination}` })).toHaveCount(0)
  await page.getByRole('button', { name: `Enable ${destination}` }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Enable connection' }).click()
  await expect(page.getByRole('row').filter({ hasText: destination })).not.toContainText('Disabled')
})
