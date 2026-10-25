import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

test.use({ viewport: { width: 375, height: 812 } })

test('at phone width the menu is a drawer and lists are cards that fit the screen', async ({
  page,
  baseURL,
}) => {
  const { name } = await createPipeline(await apiAs(baseURL!))
  await signIn(page)

  const menu = page.getByRole('button', { name: 'Open menu' })
  await expect(page.getByRole('navigation').getByRole('link', { name: 'Pipelines' })).toBeHidden()
  await menu.click()
  await page.getByRole('navigation').getByRole('link', { name: 'Pipelines' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Pipelines' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Open menu' })).toHaveAttribute('aria-expanded', 'false')

  // A card per row: no header row, and each cell carries its column's name.
  const row = page.getByRole('row').filter({ hasText: name })
  await expect(row).toBeVisible()
  await expect(page.getByRole('row').filter({ hasText: 'Last run' }).first()).toBeHidden()
  await expect(row.locator('[data-label="Route"]')).toBeVisible()

  const overflow = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth)
  expect(overflow).toBeLessThanOrEqual(0)
})
