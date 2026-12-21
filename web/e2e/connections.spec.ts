import { DEMO_DB, apiAs, closeSaved, createConnection, expect, signIn, test, uid } from './fixtures'

for (const role of ['Source', 'Destination', 'Both'] as const) {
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
    await page.getByRole('textbox', { name: 'Schema' }).fill(role === 'Destination' ? 'dst' : 'src')
    await page.getByRole('combobox', { name: 'SSL mode' }).click()
    await page.getByRole('option', { name: 'disable', exact: true }).click()
    await page.getByRole('textbox', { name: 'User' }).fill(DEMO_DB.user)
    await page.getByRole('textbox', { name: 'Password' }).fill(DEMO_DB.password)
    await page.getByRole('button', { name: 'Create connection' }).click()
    await closeSaved(page)

    await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
    const row = page.getByRole('row').filter({ hasText: name })
    // Created only because its check passed (#288); Test shows the same checks.
    await row.getByRole('button', { name: `Test ${name}` }).click()
    const dialog = page.getByRole('dialog', { name: `Test ${name}` })
    await expect(dialog.getByRole('status')).toHaveText('Every check passed.')
    await expect(dialog.getByRole('list', { name: 'Checks' })).toContainText('Connects')
    await expect(dialog.getByRole('list', { name: 'Checks' })).toContainText(
      role === 'Destination' ? 'May create tables in schema dst' : 'May read the tables in schema src',
    )
    await dialog.getByRole('button', { name: 'Close' }).click()
  })
}

// The settings form is rows of two: Host with a short Port beside it, then Database and Schema
// sharing the next row. On a phone it is one column, where Host and Port stay together. The team
// boxes under "Admins and the teams ticked" flow into columns too, so many teams aren't one tall list.
for (const [width, sideBySide] of [
  [1280, true],
  [390, false],
] as const) {
  test(`at ${width}px the connection form ${sideBySide ? 'lays fields side by side' : 'is one column'}`, async ({
    page,
    baseURL,
  }) => {
    // Two teams of its own to lay out.
    const api = await apiAs(baseURL!)
    for (const name of [uid('e2e-team'), uid('e2e-team')]) {
      const created = await api.post('teams', { data: { name } })
      expect(created.ok()).toBe(true)
    }
    await page.setViewportSize({ width, height: 900 })
    await signIn(page)
    await page.goto('/connections/new')
    await page.getByRole('button', { name: /PostgreSQL/ }).click()
    // Measured once the page has arrived: while it rises into place every box in it is moving,
    // and two boxes on one row, read one after the other, differ by what it rose in between.
    // Only what ends is waited for: a spinner or a pulse never does.
    await page.getByRole('main').evaluate((el) =>
      Promise.all(
        el
          .getAnimations({ subtree: true })
          .filter((a) => a.effect?.getComputedTiming().endTime !== Infinity)
          .map((a) => a.finished),
      ),
    )
    const host = (await page.getByRole('textbox', { name: 'Host' }).boundingBox())!
    const port = (await page.getByRole('spinbutton', { name: 'Port' }).boundingBox())!
    const database = (await page.getByRole('textbox', { name: 'Database' }).boundingBox())!
    const schema = (await page.getByRole('textbox', { name: 'Schema' }).boundingBox())!
    expect(port.y).toBe(host.y)
    expect(port.x).toBeGreaterThan(host.x + host.width)
    expect(port.width).toBeLessThan(host.width)
    expect(database.y).toBeGreaterThan(host.y + host.height)
    if (sideBySide) {
      expect(schema.y).toBe(database.y)
      expect(schema.x).toBeGreaterThan(database.x + database.width)
      expect(schema.width).toBe(database.width)
    } else {
      expect(schema.y).toBeGreaterThan(database.y + database.height)
    }

    await page.getByRole('radio', { name: /^Admins and the teams ticked/ }).check()
    const boxes = page.getByRole('group', { name: 'Teams that can use it' }).getByRole('checkbox')
    await expect(boxes.nth(1)).toBeVisible()
    const first = (await boxes.nth(0).boundingBox())!
    const second = (await boxes.nth(1).boundingBox())!
    if (sideBySide) expect(second.y).toBe(first.y)
    else expect(second.y).toBeGreaterThan(first.y)
    expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(
      0,
    )
  })
}

test("a connection's limit on runs at once is set, shown in the list, kept by another edit and lifted", async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id, name } = await createConnection(api, 'source', 'src')
  await signIn(page)

  await page.goto(`/connections/${id}/edit`)
  const limit = page.getByRole('spinbutton', { name: 'Runs at once' })
  await expect(limit).toHaveValue('')
  await limit.fill('0')
  await expect(
    page.getByText('Enter a whole number from 1 to 1,000, or leave it empty for no limit.'),
  ).toBeVisible()
  await expect(page.getByRole('button', { name: 'Save changes' })).toBeDisabled()
  await limit.fill('3')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await closeSaved(page)

  await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toContainText('At most 3 at once')

  // An edit of something else sends the limit back as it was.
  await page.goto(`/connections/${id}/edit`)
  await expect(limit).toHaveValue('3')
  await page.getByRole('textbox', { name: 'Name' }).fill(`${name}-b`)
  await page.getByRole('button', { name: 'Save changes' }).click()
  await closeSaved(page)
  await expect(page.getByRole('row').filter({ hasText: `${name}-b` })).toContainText('At most 3 at once')

  await page.goto(`/connections/${id}/edit`)
  await limit.fill('')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await closeSaved(page)
  await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: `${name}-b` })).not.toContainText('at once')
  expect((await (await api.get(`connections/${id}`)).json()).max_concurrent_runs).toBeNull()
})

test('a restricted connection with a limit still shows its name beside both tags', async ({
  page,
  baseURL,
}) => {
  // Both tags in the name's cell once took all of its width, and the name none.
  const api = await apiAs(baseURL!)
  const { id, name } = await createConnection(api, 'source', 'src')
  const stored = await (await api.get(`connections/${id}`)).json()
  const saved = await api.patch(`connections/${id}`, {
    data: { name, config: stored.config, access_teams: [], max_concurrent_runs: 1000 },
  })
  expect(saved.ok()).toBe(true)
  await signIn(page)
  await page.goto('/connections')

  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toContainText('Restricted')
  await expect(row).toContainText('At most 1,000 at once')
  const shown = await row.getByRole('link', { name }).boundingBox()
  expect(shown!.width).toBeGreaterThan(100)
  await expect(page.getByText(/^At most N at once: /)).toBeVisible()
})

test('a connection that does not connect is not created, and is once it is corrected', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const name = uid('e2e-checked')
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
  await page.getByRole('textbox', { name: 'Password' }).fill('not-the-password')
  await page.getByRole('button', { name: 'Create connection' }).click()

  const dialog = page.getByRole('dialog', { name: 'Check connection' })
  await expect(dialog.getByRole('status')).toHaveText('A check failed.')
  await expect(dialog.getByRole('list', { name: 'Checks' })).toContainText('password authentication failed')
  await expect(dialog.getByRole('button', { name: 'Create connection' })).toBeDisabled()
  const listed = await (await api.get('connections')).json()
  expect(listed.some((c: { name: string }) => c.name === name)).toBe(false)

  // Back in the form, as it was typed: only the password is corrected.
  await dialog.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('textbox', { name: 'Host' })).toHaveValue(DEMO_DB.host)
  await page.getByRole('textbox', { name: 'Password' }).fill(DEMO_DB.password)
  await page.getByRole('button', { name: 'Create connection' }).click()
  await closeSaved(page)

  await expect(page.getByRole('heading', { level: 1, name: 'Connections' })).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: name })).toBeVisible()
})

test('a schema the user may not use is said in the check, with nothing saved', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  const name = uid('e2e-no-schema')
  await signIn(page)
  await page.goto('/connections/new')
  await page.getByRole('button', { name: /PostgreSQL/ }).click()
  await page.getByRole('textbox', { name: 'Name' }).fill(name)
  await page.getByRole('textbox', { name: 'Host' }).fill(DEMO_DB.host)
  await page.getByRole('spinbutton', { name: 'Port' }).fill(String(DEMO_DB.port))
  await page.getByRole('textbox', { name: 'Database' }).fill(DEMO_DB.database)
  await page.getByRole('textbox', { name: 'Schema' }).fill('no_such_schema')
  await page.getByRole('combobox', { name: 'SSL mode' }).click()
  await page.getByRole('option', { name: 'disable', exact: true }).click()
  await page.getByRole('textbox', { name: 'User' }).fill(DEMO_DB.user)
  await page.getByRole('textbox', { name: 'Password' }).fill(DEMO_DB.password)
  await page.getByRole('button', { name: 'Create connection' }).click()

  const dialog = page.getByRole('dialog', { name: 'Check connection' })
  await expect(dialog.getByRole('list', { name: 'Checks' })).toContainText(
    'Schema no_such_schema does not exist in this database.',
  )
  await expect(dialog.getByRole('button', { name: 'Create connection' })).toBeDisabled()
  const listed = await (await api.get('connections')).json()
  expect(listed.some((c: { name: string }) => c.name === name)).toBe(false)
})
