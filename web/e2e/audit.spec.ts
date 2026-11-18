import { ADMIN, apiAs, createPipeline, expect, signIn, test } from './fixtures'

test('an action is recorded with who made it and what, and the area filter narrows the log', async ({
  page,
  baseURL,
}) => {
  const { id, name } = await createPipeline(await apiAs(baseURL!))
  await signIn(page)
  await page.goto('/admin/audit')
  await expect(page.getByRole('heading', { level: 1, name: 'Audit log' })).toBeVisible()

  // Newest first: the pipeline just made is on the first page, by the admin, linked to its page.
  const created = page
    .getByRole('row')
    .filter({ has: page.getByRole('link', { name, exact: true }) })
    .filter({ has: page.getByRole('cell', { name: 'Created pipeline', exact: true }) })
  await expect(created).toHaveCount(1)
  await expect(created).toContainText(ADMIN.email)

  // Opening the row shows the exact time and the target's id.
  await created.getByRole('button').first().click()
  await expect(page.getByText(id, { exact: true })).toBeVisible()

  // The area filter keeps the pipeline's event under Pipelines and drops it under Roles, and is
  // kept in the address.
  await page.getByRole('combobox', { name: 'Filter by area' }).click()
  await page.getByRole('option', { name: 'Pipelines' }).click()
  await expect(page).toHaveURL(/[?&]area=pipeline\./)
  await expect(created).toHaveCount(1)
  await page.getByRole('combobox', { name: 'Filter by area' }).click()
  await page.getByRole('option', { name: 'Roles' }).click()
  await expect(page).toHaveURL(/[?&]area=role\./)
  // A paged list keeps its rows until the new answer comes, so the link goes only with it.
  await expect(page.getByRole('link', { name, exact: true })).toHaveCount(0)
})
