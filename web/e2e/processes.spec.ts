import { ADMIN, expect, signIn, test } from './fixtures'

test("the Processes page lists the stack's scheduler and worker as running", async ({ page }) => {
  await signIn(page, ADMIN)
  await page.getByRole('navigation').getByRole('link', { name: 'Processes' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Processes' })).toBeVisible()

  for (const role of ['Scheduler', 'Worker']) {
    const row = page
      .getByRole('row')
      .filter({ has: page.getByRole('cell', { name: role, exact: true }) })
      .first()
    await expect(row.getByText('Running', { exact: true })).toBeVisible()
  }
})
