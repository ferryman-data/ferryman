import { DEMO_DB, MEMBER, apiAs, closeSaved, expect, signIn, test, uid } from './fixtures'

test('a connection restricted to admins is listed for a member, but they cannot use it', async ({
  page,
  baseURL,
}) => {
  const name = uid('e2e-restricted')
  await signIn(page)
  await page.goto('/connections/new')
  await page.getByRole('button', { name: /PostgreSQL/ }).click()
  await page.getByRole('textbox', { name: 'Name' }).fill(name)
  await page.getByRole('textbox', { name: 'Host' }).fill(DEMO_DB.host)
  await page.getByRole('spinbutton', { name: 'Port' }).fill(String(DEMO_DB.port))
  await page.getByRole('textbox', { name: 'Database' }).fill(DEMO_DB.database)
  await page.getByRole('textbox', { name: 'Schema' }).fill('src')
  await page.getByRole('combobox', { name: 'SSL mode' }).click()
  await page.getByRole('option', { name: 'disable', exact: true }).click()
  await page.getByRole('textbox', { name: 'User' }).fill(DEMO_DB.user)
  await page.getByRole('textbox', { name: 'Password' }).fill(DEMO_DB.password)
  await page.getByRole('radio', { name: /^Admins and the roles ticked/ }).check()
  await expect(page.getByText('With none ticked, only admins can use it.')).toBeVisible()
  await page.getByRole('button', { name: 'Create connection' }).click()
  await closeSaved(page)
  await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: name })).toContainText('Restricted')

  // A member sees it, marked, with nothing that would use its credentials.
  await page.getByRole('button', { name: /^Account/ }).click()
  await page.getByRole('menuitem', { name: 'Sign out' }).click()
  await signIn(page, MEMBER)
  await page.goto('/connections')
  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toContainText('Restricted')
  await expect(row.getByRole('link', { name })).toHaveCount(0)

  // In the wizard it is listed, disabled, with the reason.
  await page.goto('/pipelines/new')
  await page.getByRole('combobox', { name: 'Source connection' }).click()
  const option = page.getByRole('option', { name: new RegExp(name) })
  await expect(option).toHaveAttribute('aria-disabled', 'true')
  await expect(option).toContainText('No access')

  // And the API refuses it, whatever the page offers.
  const api = await apiAs(baseURL!, MEMBER)
  const connections = (await (await api.get('connections')).json()) as { id: string; name: string }[]
  const id = connections.find((c) => c.name === name)!.id
  const streams = await api.get(`connections/${id}/streams`)
  expect(streams.status()).toBe(403)
})
