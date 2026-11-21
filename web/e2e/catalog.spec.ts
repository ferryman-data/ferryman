import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

test('the catalog browses a destination down to the columns of a table a pipeline wrote', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id, name } = await createPipeline(api)
  const table = name.replaceAll('-', '_')
  const pipeline = await (await api.get(`pipelines/${id}`)).json()
  expect((await api.post(`pipelines/${id}/runs`)).status()).toBe(201)
  await expect
    .poll(async () => (await (await api.get(`pipelines/${id}/runs`)).json()).items[0]?.status, {
      timeout: 60_000,
    })
    .toBe('SUCCEEDED')

  await signIn(page)
  await page.getByRole('link', { name: 'Catalog' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Catalog' })).toBeVisible()
  const tree = page.getByRole('navigation', { name: 'Destinations' })
  const details = page.getByRole('region', { name: 'Details' })

  await tree.getByRole('button', { name: pipeline.destination_connection_name, exact: true }).click()
  await expect(details.getByRole('heading', { name: pipeline.destination_connection_name })).toBeVisible()
  await expect(details.getByRole('link', { name, exact: true })).toBeVisible()

  await tree.getByRole('button', { name: 'dst', exact: true }).click()
  const row = details.getByRole('row').filter({ hasText: table })
  await expect(row.getByRole('link', { name, exact: true })).toBeVisible()

  await tree.getByRole('button', { name: table, exact: true }).click()
  await expect(details.getByRole('heading', { name: `dst.${table}` })).toBeVisible()
  for (const column of ['id', 'name', 'updated_at', '_extracted_at'])
    await expect(details.getByRole('cell', { name: new RegExp(`^${column}\\b`) })).toBeVisible()
  await expect(details.getByRole('row').filter({ hasText: /^id/ })).toContainText('Key')
  // #450: the fixture's pipeline doesn't soft-delete, so its table has no _deleted_at.
  await expect(details.getByRole('cell', { name: /^_deleted_at\b/ })).toHaveCount(0)
})
