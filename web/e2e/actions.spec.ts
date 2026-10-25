import { type Locator } from '@playwright/test'
import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

const heights = (dialog: Locator) =>
  dialog.getByRole('button').evaluateAll((buttons) => buttons.map((b) => b.getBoundingClientRect().height))

test('pause and resume change the status shown under the title', async ({ page, baseURL }) => {
  const { id, name } = await createPipeline(await apiAs(baseURL!))
  await signIn(page)
  await page.goto(`/pipelines/${id}`)

  await page.getByRole('button', { name: `Pause schedule for ${name}` }).click()
  await expect(page.getByText('Paused', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: `Resume schedule for ${name}` }).click()
  await expect(page.getByText('Active', { exact: true })).toBeVisible()
})

test('a restart from the beginning is shown until it is cancelled', async ({ page, baseURL }) => {
  const { id, name } = await createPipeline(await apiAs(baseURL!))
  await signIn(page)
  await page.goto(`/pipelines/${id}`)

  await page.getByRole('button', { name: `Restart ${name} from…` }).click()
  const dialog = page.getByRole('dialog', { name: `Restart ${name}` })
  await dialog.getByRole('radio', { name: /^The beginning/ }).check()
  await dialog.getByRole('switch', { name: 'Run now' }).uncheck()
  await dialog.getByRole('button', { name: 'Restart' }).click()

  const notice = page.getByRole('status').filter({ hasText: 'The next run starts from the beginning' })
  await expect(notice).toContainText('it reads the whole table')
  await notice.getByRole('button', { name: 'Cancel restart' }).click()
  await expect(notice).toHaveCount(0)
})

// A dialog rendered inside the page head once took the head's button style (#77): its Cancel was
// 28px tall beside a 32px Delete. Every dialog's buttons are one height wherever it opens.
test('the delete dialog looks the same from the list and from the page, and deletes', async ({
  page,
  baseURL,
}) => {
  const { id, name } = await createPipeline(await apiAs(baseURL!))
  await signIn(page)

  await page.goto('/pipelines')
  await page.getByRole('button', { name: `Delete ${name}` }).click()
  const fromList = page.getByRole('dialog', { name: 'Delete pipeline' })
  const listHeights = await heights(fromList)
  await fromList.getByRole('button', { name: 'Cancel' }).click()

  await page.goto(`/pipelines/${id}`)
  await page.getByRole('button', { name: `Delete ${name}` }).click()
  const fromPage = page.getByRole('dialog', { name: 'Delete pipeline' })
  const pageHeights = await heights(fromPage)
  expect(new Set(pageHeights).size).toBe(1)
  expect(pageHeights).toEqual(listHeights)

  await fromPage.getByRole('button', { name: 'Delete', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Pipelines' })).toBeVisible()
  await expect(page.getByRole('searchbox', { name: 'Filter pipelines by name' })).toBeVisible()
  await expect(page.getByRole('link', { name, exact: true })).toHaveCount(0)
})
