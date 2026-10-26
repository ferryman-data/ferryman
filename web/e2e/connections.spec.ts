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

// The settings form fills the page in up to three columns, and stacks into one on a phone.
for (const [width, sideBySide] of [
  [1280, true],
  [390, false],
] as const) {
  test(`at ${width}px the connection form ${sideBySide ? 'lays fields side by side' : 'is one column'}`, async ({
    page,
  }) => {
    await page.setViewportSize({ width, height: 900 })
    await signIn(page)
    await page.goto('/connections/new')
    await page.getByRole('button', { name: /PostgreSQL/ }).click()
    const host = (await page.getByRole('textbox', { name: 'Host' }).boundingBox())!
    const database = (await page.getByRole('textbox', { name: 'Database' }).boundingBox())!
    if (sideBySide) {
      expect(database.y).toBe(host.y)
      expect(database.x).toBeGreaterThan(host.x + host.width)
    } else {
      expect(database.y).toBeGreaterThan(host.y + host.height)
    }
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(
      0,
    )
  })
}
