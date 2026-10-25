import { request } from '@playwright/test'
import { expect, signIn, test, uid } from './fixtures'

test('a key is shown once, works as a bearer token, and stops working when revoked', async ({
  page,
  baseURL,
}) => {
  const name = uid('e2e-key')
  await signIn(page)
  await page.goto('/admin/api-keys')
  await page.getByRole('link', { name: '+ New key' }).click()
  await expect(page.getByRole('heading', { level: 1, name: /New API key/ })).toBeVisible()
  await page.getByRole('textbox', { name: 'Name', exact: true }).fill(name)
  // Ticking a permission ticks what it needs: viewing pipelines needs viewing runs.
  await page.getByLabel('See pipelines and their configuration').check()
  await expect(page.getByLabel('See run history')).toBeChecked()
  await page.getByRole('button', { name: 'Create key' }).click()

  const shown = page.getByRole('dialog', { name: 'Copy your new API key' })
  const token = await shown.getByLabel('New API key').inputValue()
  expect(token).toMatch(/^drk_/)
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
