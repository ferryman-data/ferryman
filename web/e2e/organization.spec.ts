import { apiAs, expect, signIn, test, uid } from './fixtures'

test('an admin renames the organization, and the new name is shown in the sidebar and kept', async ({
  page,
  baseURL,
}) => {
  // The one organization every spec shares: its name is put back however the spec ends.
  const api = await apiAs(baseURL!)
  const before = ((await (await api.get('me')).json()) as { tenant_name: string }).tenant_name
  const renamed = uid('e2e-org')
  try {
    await signIn(page)
    await page.goto('/admin/organization')
    await expect(page.getByRole('heading', { level: 1, name: 'Organization' })).toBeVisible()
    const name = page.getByRole('textbox', { name: 'Name' })
    await expect(name).toHaveValue(before)
    // Nothing to save until the name changes.
    await expect(page.getByRole('button', { name: 'Save name' })).toBeDisabled()

    await name.fill(renamed)
    await page.getByRole('button', { name: 'Save name' }).click()
    await expect(
      page.getByRole('status').filter({ hasText: `Organization renamed to ${renamed}` }),
    ).toBeVisible()
    const sidebar = page.getByRole('complementary')
    await expect(sidebar).toContainText(renamed)

    await page.reload()
    await expect(page.getByRole('textbox', { name: 'Name' })).toHaveValue(renamed)
    await expect(sidebar).toContainText(renamed)
  } finally {
    expect((await api.patch('organization', { data: { name: before } })).status()).toBe(200)
  }
})
