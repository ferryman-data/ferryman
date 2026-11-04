import { expect, signIn, test, uid } from './fixtures'

test('a role is made on its own page, then given to a new user from a dialog', async ({ page }) => {
  const role = uid('e2e-role')
  const email = `${uid('e2e-user')}@e2e.dev`
  await signIn(page)

  await page.goto('/admin/roles')
  await page.getByRole('link', { name: 'New role' }).click()
  await expect(page.getByRole('heading', { level: 1, name: /New role/ })).toBeVisible()
  await page.getByRole('textbox', { name: 'Name' }).fill(role)
  await page.getByLabel('See run history').check()
  await page.getByRole('button', { name: 'Save role' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Roles' })).toBeVisible()
  await page.getByRole('link', { name: role }).click()
  await expect(page.getByRole('heading', { level: 1, name: new RegExp(role) })).toBeVisible()
  await expect(page.getByLabel('See run history')).toBeChecked()

  await page.goto('/admin/users')
  await page.getByRole('button', { name: 'New user' }).click()
  const dialog = page.getByRole('dialog', { name: 'New user' })
  await dialog.getByRole('textbox', { name: 'Email' }).fill(email)
  await dialog.getByLabel('Initial password', { exact: true }).fill('e2e-password')
  await dialog.getByLabel('Confirm initial password').fill('e2e-password')
  await dialog.getByRole('combobox', { name: 'Role' }).click()
  await page.getByRole('option', { name: role }).click()
  // Enter in a field creates, as on every other form.
  await dialog.getByLabel('Confirm initial password').press('Enter')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('row').filter({ hasText: email })).toContainText(role)
})
