import { request } from '@playwright/test'
import { apiAs, expect, signIn, test, uid } from './fixtures'

test('a key is shown once, works as a bearer token, and stops working when revoked', async ({
  page,
  baseURL,
}) => {
  const name = uid('e2e-key')
  await signIn(page)
  await page.goto('/admin/api-keys')
  await page.getByRole('link', { name: 'New API key' }).click()
  await expect(page.getByRole('heading', { level: 1, name: /New API key/ })).toBeVisible()
  await page.getByRole('textbox', { name: 'Name', exact: true }).fill(name)
  // Ticking a permission ticks what it needs: viewing pipelines needs viewing runs.
  await page.getByLabel('See pipelines and their configuration').check()
  await expect(page.getByLabel('See run history')).toBeChecked()
  await page.getByRole('button', { name: 'Create key' }).click()

  const shown = page.getByRole('dialog', { name: 'Copy your new API key' })
  const token = await shown.getByLabel('New API key').inputValue()
  expect(token).toMatch(/^drk_/)
  // Copy says so in the dialog: a toast showed only under the backdrop.
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])
  await shown.getByRole('button', { name: 'Copy' }).click()
  await expect(shown.getByRole('status')).toHaveText('Key copied to the clipboard.')
  await expect(shown.getByRole('button', { name: 'Copied' })).toBeVisible()
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(token)
  await shown.getByRole('button', { name: 'Done' }).click()
  // Done goes back to the list, where the key is listed by name and prefix only.
  await expect(page.getByRole('heading', { level: 1, name: 'API keys' })).toBeVisible()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  // Gone from the page once the dialog closes: it was the only copy.
  await expect(page.locator(`input[value="${token}"]`)).toHaveCount(0)

  // No cookie and no CSRF header: the key alone authenticates, through the same /api prefix.
  const client = await request.newContext({ baseURL: `${baseURL}/api/` })
  const auth = { Authorization: `Bearer ${token}` }
  expect((await client.get('pipelines', { headers: auth })).status()).toBe(200)
  expect((await client.get('users', { headers: auth })).status()).toBe(403)

  await page.getByRole('button', { name: `Revoke ${name}` }).click()
  await page.getByRole('dialog', { name: 'Revoke API key' }).getByRole('button', { name: 'Revoke' }).click()
  await expect(page.getByRole('button', { name: `Revoke ${name}` })).toHaveCount(0)
  expect((await client.get('pipelines', { headers: auth })).status()).toBe(401)
})

test('rotating a key gives it a new secret, shown once, and the old one stops working at once', async ({
  page,
  baseURL,
}) => {
  const name = uid('e2e-rotate')
  const admin = await apiAs(baseURL!)
  const created = await admin.post('api-keys', {
    data: { name, permissions: ['pipelines:view', 'runs:view'] },
  })
  expect(created.status()).toBe(201)
  const { token: old } = (await created.json()) as { token: string }
  const client = await request.newContext({ baseURL: `${baseURL}/api/` })
  const as = (token: string) => ({ headers: { Authorization: `Bearer ${token}` } })
  expect((await client.get('pipelines', as(old))).status()).toBe(200)

  await signIn(page)
  await page.goto('/admin/api-keys')
  await page.getByRole('button', { name: `Rotate ${name}` }).click()
  const dialog = page.getByRole('dialog', { name: 'Rotate API key' })
  await expect(dialog).toContainText('The current secret stops working at once')
  await dialog.getByRole('radio', { name: '30 days' }).check()
  await dialog.getByRole('button', { name: 'Rotate key' }).click()

  const shown = page.getByRole('dialog', { name: 'Copy your new API key' })
  const token = await shown.getByLabel('New API key').inputValue()
  expect(token).toMatch(/^drk_/)
  expect(token).not.toBe(old)
  await shown.getByRole('button', { name: 'Done' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)

  // The same key, by name, with the same permissions: only its secret changed.
  await expect(page.getByRole('button', { name: `Rotate ${name}` })).toHaveCount(1)
  expect((await client.get('pipelines', as(old))).status()).toBe(401)
  expect((await client.get('pipelines', as(token))).status()).toBe(200)
  expect((await client.get('users', as(token))).status()).toBe(403)
})

test('a key limited to other addresses is refused, until the client address is allowed', async ({
  page,
  baseURL,
}) => {
  const name = uid('e2e-limited')
  const admin = await apiAs(baseURL!)
  const created = await admin.post('api-keys', {
    data: { name, permissions: ['pipelines:view', 'runs:view'], allowed_ips: ['192.0.2.0/24'] },
  })
  expect(created.status()).toBe(201)
  const { token } = (await created.json()) as { token: string }

  const client = await request.newContext({ baseURL: `${baseURL}/api/` })
  const auth = { Authorization: `Bearer ${token}` }
  const refused = await client.get('pipelines', { headers: auth })
  expect(refused.status()).toBe(403)
  const detail = ((await refused.json()) as { detail: string }).detail
  const seen = detail.replace("This API key can't be used from ", '')
  // The address the API judged is this client's, forwarded by the web proxy, not the proxy's
  // own (10.211.88.10 in the compose stack).
  expect(seen).toMatch(/^[0-9a-f.:]+$/)
  expect(seen).not.toBe('10.211.88.10')

  await signIn(page)
  await page.goto('/admin/api-keys')
  await page.getByRole('button', { name: `Edit addresses for ${name}` }).click()
  const dialog = page.getByRole('dialog', { name: 'Allowed addresses' })
  await dialog.getByLabel('Addresses and ranges').fill(seen)
  await dialog.getByRole('button', { name: 'Save addresses' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('row').filter({ hasText: name })).toContainText(seen)
  expect((await client.get('pipelines', { headers: auth })).status()).toBe(200)
})
