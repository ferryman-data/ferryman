import { apiAs, createFailingPipeline, expect, signIn, test } from './fixtures'

test('runs filter by pipeline and status, a run opens to its detail, and a waiting retry is canceled', async ({
  page,
  baseURL,
}) => {
  // A run that fails, and its retry waiting an hour: queued, and claimed by no worker until then,
  // so it is still there to cancel.
  const api = await apiAs(baseURL!)
  const { id, name } = await createFailingPipeline(api, { max_retries: 1, retry_delay_seconds: 3600 })
  expect((await api.post(`pipelines/${id}/runs`)).status()).toBe(201)
  await expect
    .poll(
      async () =>
        ((await (await api.get(`pipelines/${id}/runs`)).json()).items as { status: string }[])
          .map((r) => r.status)
          .join(' '),
      { timeout: 60_000 },
    )
    .toBe('QUEUED FAILED')

  await signIn(page)
  await page.goto('/runs')
  await expect(page.getByRole('heading', { level: 1, name: 'Runs' })).toBeVisible()
  const rows = page.getByRole('row').filter({ has: page.getByRole('link', { name, exact: true }) })

  // Filtered to the pipeline: its two runs and no others, kept in the address.
  await page.getByRole('combobox', { name: 'Filter by pipeline' }).click()
  await page.getByRole('option', { name, exact: true }).click()
  await expect(page).toHaveURL(new RegExp(`[?&]pipeline=${id}`))
  await expect(rows).toHaveCount(2)
  await expect(page.getByRole('link', { name: /^e2e-/ })).toHaveCount(2)

  // And to a status: the failed run alone.
  await page.getByRole('combobox', { name: 'Filter by status' }).click()
  await page.getByRole('option', { name: 'Failed', exact: true }).click()
  await expect(page).toHaveURL(/[?&]status=failed/)
  await expect(rows).toHaveCount(1)

  // Opened, a run says why it failed, in the source's own words, and names itself.
  await rows.getByRole('button', { name: 'Failed' }).click()
  const failed = (await (await api.get(`pipelines/${id}/runs?status=FAILED`)).json()).items[0] as {
    id: string
  }
  const detail = page.getByRole('row').filter({ hasText: `run ${failed.id}` })
  await expect(detail).toContainText(/password authentication failed/)
  await expect(detail).toContainText(`run ${failed.id}`)
  await expect(detail.getByRole('button', { name: 'Cancel run' })).toHaveCount(0)

  // The waiting retry is still active, so it offers Cancel; canceled, it says so.
  await page.getByRole('combobox', { name: 'Filter by status' }).click()
  // Running is a run under way at any stage, a queued one included.
  await page.getByRole('option', { name: 'Running', exact: true }).click()
  await expect(rows).toHaveCount(1)
  await rows.getByRole('button', { name: 'Queued' }).click()
  await page.getByRole('button', { name: 'Cancel run' }).click()
  await page
    .getByRole('dialog', { name: 'Cancel run' })
    .getByRole('button', { name: 'Cancel this run' })
    .click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect
    .poll(async () => (await (await api.get(`pipelines/${id}/runs`)).json()).items[0].status)
    .toBe('CANCELED')
  await page.getByRole('combobox', { name: 'Filter by status' }).click()
  await page.getByRole('option', { name: 'Canceled', exact: true }).click()
  await expect(rows).toHaveCount(1)
  await expect(rows.getByRole('button', { name: 'Canceled' })).toBeVisible()
})
