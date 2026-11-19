import { apiAs, createFailingPipeline, createPipeline, expect, signIn, test } from './fixtures'

test.use({ viewport: { width: 1024, height: 768 } })

// At 1024 the 224px sidebar left the pipelines table 111px short, and its sticky actions covered
// Last run. The sidebar is a rail of icons here, and each list fits its frame.
test('at 1024 the sidebar is a rail of named icons and the lists fit', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  await createPipeline(api)
  // A pipeline whose last run is still active, a retry waiting an hour: its Last run shows the run's
  // five stages beside its status and time, which once pushed the table 5px past its frame.
  const waiting = await createFailingPipeline(api, { max_retries: 1, retry_delay_seconds: 3600 })
  expect((await api.post(`pipelines/${waiting.id}/runs`)).status()).toBe(201)
  let retry = ''
  await expect
    .poll(
      async () => {
        const runs = (await (await api.get(`pipelines/${waiting.id}/runs`)).json()).items as {
          id: string
          status: string
        }[]
        retry = runs[0]?.id ?? ''
        return runs.map((r) => r.status).join(' ')
      },
      { timeout: 60_000 },
    )
    .toBe('QUEUED FAILED')
  await signIn(page)

  const link = page.getByRole('navigation').getByRole('link', { name: 'Connections' })
  await expect(link).toBeVisible()
  const sidebar = await page.getByRole('complementary').boundingBox()
  expect(sidebar!.width).toBeLessThanOrEqual(64)
  await link.hover()
  await expect(page.getByTestId('tooltip')).toHaveText('Connections')

  for (const path of ['/pipelines', '/admin/api-keys', '/admin/audit']) {
    await page.goto(path)
    const table = page.getByRole('table')
    await expect(table.getByRole('row').nth(1)).toBeVisible()
    // A skeleton row is a row too: on the pipelines list, wait for the run in flight itself, so
    // the width is measured with its stages on screen.
    if (path === '/pipelines') {
      await expect(table.getByRole('link', { name: waiting.name, exact: true })).toBeVisible()
      await expect(
        table.getByRole('row').filter({ hasText: waiting.name }).getByRole('progressbar'),
      ).toBeVisible()
    }
    // The scroll frame is the table's parent.
    const over = await table.evaluate((t) => t.parentElement!.scrollWidth - t.parentElement!.clientWidth)
    expect(over, path).toBeLessThanOrEqual(0)
  }
  // Left queued, it would show in every list after this spec.
  expect((await api.post(`runs/${retry}/cancel`)).status()).toBe(200)
})
