import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

test("a pipeline's edit form saves a new schedule and retries, shown on its page and kept", async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id, name } = await createPipeline(api)
  await signIn(page)
  await page.goto(`/pipelines/${id}`)
  const schedule = page.getByRole('region', { name: 'Schedule' })
  await expect(schedule).toContainText('Manual')

  await page.getByRole('link', { name: 'Edit', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: new RegExp(name) })).toBeVisible()
  await expect(page.getByRole('radio', { name: /^Manual/ })).toBeChecked()
  await page.getByRole('radio', { name: /^Fixed interval/ }).check()
  await page.getByRole('group', { name: 'Run every' }).getByRole('button', { name: '6h' }).click()
  await page.getByRole('spinbutton', { name: 'Retries after a failure' }).fill('0')
  await expect(page.getByText('A failed run fails for good at once.')).toBeVisible()
  await page.getByRole('button', { name: 'Save changes' }).click()

  // Saved, the form goes back to the pipeline's page, which shows the new settings.
  await expect(page).toHaveURL(new RegExp(`/pipelines/${id}$`))
  await expect(page.getByRole('status').filter({ hasText: `${name}: pipeline updated` })).toBeVisible()
  await expect(schedule).toContainText('every 6h')
  await expect(schedule).toContainText('Not retried')

  // Kept: read again from the server, on the page and by the API.
  await page.reload()
  await expect(schedule).toContainText('every 6h')
  await expect(schedule).toContainText('Not retried')
  const saved = (await (await api.get(`pipelines/${id}`)).json()) as {
    schedule_type: string
    schedule_config: { interval_seconds: number }
    max_retries: number
  }
  expect(saved.schedule_type).toBe('FIXED_INTERVAL')
  expect(saved.schedule_config.interval_seconds).toBe(21600)
  expect(saved.max_retries).toBe(0)
})
