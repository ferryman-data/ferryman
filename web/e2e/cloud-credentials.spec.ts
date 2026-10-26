import { expect, signIn, test, uid } from './fixtures'

// The test button is left out: it signs in to Microsoft or AWS, which CI must not depend on.
test('an admin adds a cloud credential for admins only, renames it and deletes it', async ({ page }) => {
  const name = uid('e2e-cloud')
  await signIn(page)
  await page.goto('/admin/organisation')
  await page.getByRole('link', { name: '+ New cloud credential' }).click()

  await page.getByRole('textbox', { name: 'Name', exact: true }).fill(name)
  await page.getByRole('textbox', { name: 'Directory (tenant) ID' }).fill('contoso.onmicrosoft.com')
  await page
    .getByRole('textbox', { name: 'Application (client) ID' })
    .fill('aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee')
  await page.locator('#cc-secret').fill('not-a-real-secret')
  await expect(page.getByRole('radio', { name: /Admins and the roles ticked/ })).toBeChecked()
  await page.getByRole('button', { name: 'Add credential' }).click()

  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toContainText('Microsoft Azure')
  await expect(row).toContainText('Admins only')
  await expect(page.locator('body')).not.toContainText('not-a-real-secret')

  await row.getByRole('link', { name }).click()
  await expect(page.locator('#cc-secret')).toHaveAttribute('placeholder', '•••••••• unchanged')
  await page.getByRole('textbox', { name: 'Name', exact: true }).fill(`${name}-2`)
  await page.getByRole('button', { name: 'Save changes' }).click()

  const renamed = page.getByRole('row').filter({ hasText: `${name}-2` })
  await renamed.getByRole('button', { name: `Delete ${name}-2` }).click()
  await page
    .getByRole('dialog', { name: 'Delete cloud credential' })
    .getByRole('button', { name: 'Delete' })
    .click()
  await expect(renamed).toHaveCount(0)
})
