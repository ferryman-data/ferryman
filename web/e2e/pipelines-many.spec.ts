import { apiAs, createConnection, expect, signIn, test } from './fixtures'

test('the wizard makes a pipeline for each of several tables', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  const source = await createConnection(api, 'source', 'src')
  const destination = await createConnection(api, 'destination', 'dst')
  // Each pipeline is named for its table and the destination, which is this spec's own.
  const names = ['demo_orders', 'demo_products'].map((t) => `src.${t} → ${destination.name}`)

  try {
    await signIn(page)
    await page.goto('/pipelines/new')
    // A click, not check(): the choice is in the address, which the router changes in a
    // transition, so the radio is ticked a moment after the click.
    await page.getByRole('radio', { name: 'Several tables' }).click()
    await expect(page.getByRole('radio', { name: 'Several tables' })).toBeChecked()

    // Route: the tables ticked, and where they all go.
    await expect(page.getByRole('heading', { level: 2, name: 'Route' })).toBeVisible()
    await page.getByRole('combobox', { name: 'Source connection' }).click()
    await page.getByRole('option', { name: source.name }).click()
    await page.getByRole('checkbox', { name: 'demo_orders' }).check()
    await page.getByRole('checkbox', { name: 'demo_products' }).check()
    await expect(page.getByText('2 selected')).toBeVisible()
    await page.getByRole('combobox', { name: /^Destination connection/ }).click()
    await page.getByRole('option', { name: destination.name }).click()
    await page.getByRole('button', { name: 'Next' }).click()

    // Behavior: the defaults, for both.
    await expect(page.getByRole('heading', { level: 2, name: 'Behavior' })).toBeVisible()
    await expect(page.getByRole('radio', { name: /^FULL_LOAD/ })).toBeChecked()
    await page.getByRole('button', { name: 'Next' }).click()

    // Schedule: by hand, so nothing runs behind the spec.
    await expect(page.getByRole('heading', { level: 2, name: 'Schedule' })).toBeVisible()
    await page.getByRole('radio', { name: /^Manual/ }).check()
    await page.getByRole('button', { name: 'Next' }).click()

    // Review & create: both checked against the source, then made.
    await expect(page.getByRole('heading', { level: 2, name: 'Review & create' })).toBeVisible()
    await expect(page.getByText('2 tables: 2 ready, 0 left out')).toBeVisible()
    await page.getByRole('button', { name: 'Create 2 pipelines' }).click()
    await expect(page.getByText('2 tables: 2 created, 0 failed, 0 left out')).toBeVisible()
    for (const name of names) await expect(page.getByRole('link', { name })).toBeVisible()

    await page.getByRole('button', { name: 'Done' }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Pipelines' })).toBeVisible()
    for (const name of names) await expect(page.getByRole('link', { name })).toBeVisible()
  } finally {
    // Their target tables are the defaults, which the next run of this spec needs free.
    const made = (await (await api.get('pipelines')).json()) as { id: string; name: string }[]
    for (const p of made.filter((p) => names.includes(p.name))) await api.delete(`pipelines/${p.id}`)
  }
})
