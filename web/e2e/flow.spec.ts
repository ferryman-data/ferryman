import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

test('data flow shows a pipeline between its connections, then its tables, and opens it', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id, name } = await createPipeline(api)
  const pipeline = await (await api.get(`pipelines/${id}`)).json()
  expect((await api.post(`pipelines/${id}/runs`)).status()).toBe(201)
  await expect
    .poll(async () => (await (await api.get(`pipelines/${id}/runs`)).json()).items[0]?.status, {
      timeout: 60_000,
    })
    .toBe('SUCCEEDED')
  const run = (await (await api.get(`pipelines/${id}/runs`)).json()).items[0]
  const rows = run.records_extracted.toLocaleString('en-US')

  await signIn(page)
  await page.getByRole('link', { name: 'Data flow' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Data flow' })).toBeVisible()

  // The source connection is a button named in words, opened from the keyboard.
  const source = page.getByRole('button', {
    name: `${pipeline.source_connection_name}: 1 pipeline reads from it, ${rows} rows. Show its tables`,
  })
  await source.focus()
  await page.keyboard.press('Enter')
  await expect(
    page.getByRole('heading', { level: 2, name: `${pipeline.source_connection_name}: tables and pipelines` }),
  ).toBeFocused()

  // The pipeline's card says how it stands and what it moved.
  const card = page.getByRole('list', { name: 'Pipelines' }).getByRole('listitem').filter({ hasText: name })
  await expect(card).toContainText('Succeeded')
  await expect(card).toContainText(`${rows} rows in 1 run`)

  // Every number is in the table too, the card's other View.
  await page.getByRole('radio', { name: 'Table' }).click()
  await expect(page.getByRole('radio', { name: 'Table' })).toBeChecked()
  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toContainText('Succeeded')
  await expect(row).toContainText(
    `${pipeline.destination_connection_name} · dst.${name.replaceAll('-', '_')}`,
  )

  // Back on the diagram, the card's name opens the pipeline.
  await page.getByRole('radio', { name: 'Diagram' }).click()
  await expect(page.getByRole('radio', { name: 'Diagram' })).toBeChecked()
  await card.getByRole('link', { name, exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: new RegExp(name) })).toBeVisible()
})
