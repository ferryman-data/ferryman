import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

test.use({ viewport: { width: 1024, height: 768 } })

// At 1024 the 224px sidebar left the pipelines table 111px short, and its sticky actions covered
// Last run. The sidebar is a rail of icons here, and each list fits its frame.
test('at 1024 the sidebar is a rail of named icons and the lists fit', async ({ page, baseURL }) => {
  await createPipeline(await apiAs(baseURL!))
  await signIn(page)

  const link = page.getByRole('navigation').getByRole('link', { name: 'Connections' })
  await expect(link).toBeVisible()
  const sidebar = await page.getByRole('complementary').boundingBox()
  expect(sidebar!.width).toBeLessThanOrEqual(64)
  await link.hover()
  await expect(page.getByTestId('tooltip')).toHaveText('Connections')

  for (const path of ['/pipelines', '/admin/api-keys', '/admin/audit']) {
    await page.goto(path)
    const table = page.getByRole('table')
    await expect(table.getByRole('row').nth(1)).toBeVisible()
    // The scroll frame is the table's parent.
    const over = await table.evaluate((t) => t.parentElement!.scrollWidth - t.parentElement!.clientWidth)
    expect(over, path).toBeLessThanOrEqual(0)
  }
})
