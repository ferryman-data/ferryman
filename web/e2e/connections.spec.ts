import { DEMO_DB, expect, signIn, test, uid } from './fixtures'

for (const role of ['Source', 'Destination'] as const) {
  test(`a ${role.toLowerCase()} connection is created through the form and tests ok`, async ({ page }) => {
    const name = uid(`e2e-form-${role.toLowerCase()}`)
    await signIn(page)
    await page.goto('/connections/new')
    await page.getByRole('radio', { name: new RegExp(`^${role}`) }).check()
    await page.getByRole('button', { name: /PostgreSQL/ }).click()

    await page.getByRole('textbox', { name: 'Name' }).fill(name)
    await page.getByRole('textbox', { name: 'Host' }).fill(DEMO_DB.host)
    await page.getByRole('spinbutton', { name: 'Port' }).fill(String(DEMO_DB.port))
    await page.getByRole('textbox', { name: 'Database' }).fill(DEMO_DB.database)
    await page.getByRole('textbox', { name: 'Schema' }).fill(role === 'Source' ? 'src' : 'dst')
    await page.getByRole('radio', { name: 'disable' }).check()
    await page.getByRole('textbox', { name: 'User' }).fill(DEMO_DB.user)
    await page.getByRole('textbox', { name: 'Password' }).fill(DEMO_DB.password)
    await page.getByRole('button', { name: 'Create connection' }).click()

    await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
    const row = page.getByRole('row').filter({ hasText: name })
    await row.getByRole('button', { name: `Test ${name}` }).click()
    await expect(page.getByText(`${name}: connected`)).toBeVisible()
  })
}
