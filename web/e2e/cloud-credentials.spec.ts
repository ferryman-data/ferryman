import { apiAs, expect, signIn, test, uid } from './fixtures'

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
  await page.getByLabel('Client secret', { exact: true }).fill('not-a-real-secret')
  await expect(page.getByRole('radio', { name: /Admins and the roles ticked/ })).toBeChecked()
  await page.getByRole('button', { name: 'Add credential' }).click()

  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toContainText('Microsoft Azure')
  await expect(row).toContainText('Admins only')
  await expect(page.locator('body')).not.toContainText('not-a-real-secret')

  await row.getByRole('link', { name }).click()
  await expect(page.getByLabel('Client secret', { exact: true })).toHaveAttribute(
    'placeholder',
    '•••••••• unchanged',
  )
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

// A connection that signs in with the credential, through the form. It isn't tested: that would
// ask Microsoft for a token. The API's answers (the credential kept, the delete refused) are real.
test('a connection signs in with a cloud credential, which then cannot be deleted', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const credential = uid('e2e-cloud')
  const created = await api.post('cloud-credentials', {
    data: {
      name: credential,
      provider: 'azure',
      settings: {
        directory_id: 'contoso.onmicrosoft.com',
        client_id: 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee',
      },
      secret: 'not-a-real-secret',
    },
  })
  expect(created.status()).toBe(201)
  const credentialId = (await created.json()).id

  const name = uid('e2e-azure-pg')
  await signIn(page)
  await page.goto('/connections/new')
  await page.getByRole('radio', { name: /^Source/ }).check()
  await page.getByRole('button', { name: /PostgreSQL/ }).click()
  await page.getByRole('textbox', { name: 'Name' }).fill(name)
  await page.getByRole('textbox', { name: 'Host' }).fill('prod.postgres.database.azure.com')
  await page.getByRole('textbox', { name: 'Database' }).fill('app')
  await page.getByRole('radio', { name: 'require', exact: true }).check()
  await page.getByRole('textbox', { name: 'User' }).fill('dataroute-app')
  await page.getByRole('radio', { name: /^Cloud credential/ }).check()
  await expect(page.getByRole('textbox', { name: 'Password' })).toHaveCount(0)
  await page.getByRole('combobox', { name: 'Cloud credential' }).click()
  await page.getByRole('option', { name: new RegExp(credential) }).click()
  await page.getByRole('button', { name: 'Create connection' }).click()

  await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page.getByRole('radio', { name: /^Cloud credential/ })).toBeChecked()
  await expect(page.getByRole('combobox', { name: 'Cloud credential' })).toContainText(credential)

  const refused = await api.delete(`cloud-credentials/${credentialId}`)
  expect(refused.status()).toBe(409)
  expect((await refused.json()).detail).toContain(name)

  // Refused from the page too: the dialog stays open and the reason is a toast, which must show
  // above the dialog's backdrop. It rendered under it, dimmed and unclickable.
  await page.goto('/admin/organisation')
  await page.getByRole('button', { name: `Delete ${credential}` }).click()
  const dialog = page.getByRole('dialog', { name: 'Delete cloud credential' })
  await dialog.getByRole('button', { name: 'Delete' }).click()
  const alert = page.getByRole('alert').filter({ hasText: name })
  await expect(alert).toBeVisible()
  await expect(dialog).toBeVisible()
  const onTop = await alert.evaluate((el) => {
    const r = el.getBoundingClientRect()
    return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2))
  })
  expect(onTop).toBe(true)
})
