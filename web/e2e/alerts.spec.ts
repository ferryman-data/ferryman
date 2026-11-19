import { apiAs, createFailingPipeline, expect, signIn, test, uid } from './fixtures'

// Nothing in the stack can take a webhook: alerts post over https only and never to a private
// address, so a channel here points at a name that never resolves (RFC 2606's .invalid). What
// the spec checks is everything up to the send: the channel, the test's answer, and an alert
// raised by a real failure, each listed under Sent alerts.
const UNREACHABLE = 'https://alerts.ferryman-e2e.invalid/hook'

test('a channel is added, its test says why it was not delivered, and a failure is listed', async ({
  page,
  baseURL,
}) => {
  const channel = uid('e2e-channel')
  await signIn(page)
  await page.goto('/admin/alerts')
  await expect(page.getByRole('heading', { level: 1, name: 'Alerts' })).toBeVisible()

  await page.getByRole('button', { name: 'New channel' }).click()
  const dialog = page.getByRole('dialog', { name: 'New alert channel' })
  await dialog.getByRole('textbox', { name: 'Name' }).fill(channel)
  await dialog.getByLabel('Webhook URL').fill(UNREACHABLE)
  await dialog.getByRole('radio', { name: 'JSON' }).check()
  await dialog.getByRole('button', { name: 'Add channel' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // Listed by its host alone: the URL is a credential, stored encrypted and never shown again.
  const row = page.getByRole('row').filter({ hasText: channel })
  await expect(row).toContainText('alerts.ferryman-e2e.invalid')
  await expect(row).toContainText('JSON')
  await expect(row).toContainText('On')

  await page.getByRole('button', { name: `Send a test alert to ${channel}` }).click()
  await expect(
    page.getByRole('alert').filter({ hasText: `${channel}: Could not reach the webhook` }),
  ).toBeVisible()
  // Under Sent alerts: its event is a cell of its own, where the channel's row only has a button.
  const sentTest = page
    .getByRole('row')
    .filter({ hasText: channel })
    .filter({ has: page.getByRole('cell', { name: 'Test', exact: true }) })
  await expect(sentTest).toContainText('Not delivered')

  // A run that fails with no retries left raises the pipeline's alert.
  const api = await apiAs(baseURL!)
  const { id, name } = await createFailingPipeline(api, { max_retries: 0 })
  expect((await api.post(`pipelines/${id}/runs`)).status()).toBe(201)
  await expect
    .poll(async () => (await (await api.get(`pipelines/${id}/runs`)).json()).items[0]?.status, {
      timeout: 60_000,
    })
    .toBe('FAILED')

  // The scheduler takes the alert and tries the channel; whether it is still pending or has
  // given up, it is listed with its pipeline, linked, and the channel it went to.
  const failure = page
    .getByRole('row')
    .filter({ hasText: channel })
    .filter({ has: page.getByRole('link', { name, exact: true }) })
  await expect
    .poll(
      async () => {
        await page.getByRole('button', { name: 'Refresh sent alerts' }).click()
        return failure.count()
      },
      { timeout: 60_000 },
    )
    .toBe(1)
  await expect(failure.getByRole('cell', { name: 'Failed', exact: true })).toBeVisible()
  await expect(failure).toContainText(`${name} failed after 1 attempt`)
})
