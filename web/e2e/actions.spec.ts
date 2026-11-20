import { type Locator } from '@playwright/test'
import { apiAs, createPipeline, expect, signIn, test } from './fixtures'

// Measured once the dialog has arrived: while it settles into place it is scaled, and so is
// every box in it.
const heights = async (dialog: Locator) => {
  await dialog.evaluate((el) => Promise.all(el.getAnimations({ subtree: true }).map((a) => a.finished)))
  return dialog
    .getByRole('button')
    .evaluateAll((buttons) => buttons.map((b) => b.getBoundingClientRect().height))
}

test('pause and resume change the status shown under the title', async ({ page, baseURL }) => {
  const { id, name } = await createPipeline(await apiAs(baseURL!))
  await signIn(page)
  await page.goto(`/pipelines/${id}`)

  await page.getByRole('button', { name: `Pause schedule for ${name}` }).click()
  await expect(page.getByText('Paused', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: `Resume schedule for ${name}` }).click()
  await expect(page.getByText('Active', { exact: true })).toBeVisible()
})

test('a past watermark two runs share is offered once, and restarting from it is shown', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id, name } = await createPipeline(api)
  // The second run reads nothing new, so it keeps the first one's watermark.
  for (const done of [1, 2]) {
    expect((await api.post(`pipelines/${id}/runs`)).status()).toBe(201)
    await expect
      .poll(
        async () =>
          (await (await api.get(`pipelines/${id}/runs`)).json()).items.filter(
            (r: { status: string }) => r.status === 'SUCCEEDED',
          ).length,
        { timeout: 60_000 },
      )
      .toBe(done)
  }
  await signIn(page)
  await page.goto(`/pipelines/${id}`)

  await page.getByRole('button', { name: `Restart ${name} from…` }).click()
  const dialog = page.getByRole('dialog', { name: `Restart ${name}` })
  await dialog.getByRole('radio', { name: /^A past watermark/ }).check()
  await dialog.getByRole('combobox', { name: 'Watermark to restart from' }).click()
  const [point] = await (await api.get(`pipelines/${id}/restart-points`)).json()
  // One option, reading as the stored watermark and nothing else.
  await expect(page.getByRole('option')).toHaveText([point.cursor_text])
  await page.keyboard.press('Escape')
  await dialog.getByRole('switch', { name: 'Run now' }).uncheck()
  await dialog.getByRole('button', { name: 'Restart' }).click()

  await expect(
    page.getByRole('status').filter({ hasText: 'The next run reads past updated_at' }),
  ).toBeVisible()
})

test('a restart from the beginning is shown until it is canceled', async ({ page, baseURL }) => {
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

// An icon button's tooltip shows on keyboard focus as well as on hover, and a disabled button
// still tells a mouse user why. The jsdom tests stub :focus-visible; this is the real browser.
test('icon button tooltips show on keyboard focus and explain a disabled button', async ({
  page,
  baseURL,
}) => {
  const api = await apiAs(baseURL!)
  const { id, name } = await createPipeline(api)
  await signIn(page)
  await page.goto(`/pipelines/${id}`)

  const tip = page.getByTestId('tooltip')
  // On this page Run now carries its name, so it has a tooltip only for a reason; Pause is the
  // icon button whose label is its tooltip.
  const pause = page.getByRole('button', { name: `Pause schedule for ${name}` })
  const run = page.getByRole('button', { name: 'Run now', exact: true })
  // Tab from the status under the title, through Restart, to Pause.
  await page.getByText('Active', { exact: true }).click()
  for (let i = 0; i < 6 && !(await pause.evaluate((el) => el === document.activeElement)); i++) {
    await page.keyboard.press('Tab')
  }
  await expect(pause).toBeFocused()
  await expect(tip).toHaveText('Pause schedule')
  await page.keyboard.press('Escape')
  await expect(tip).toHaveCount(0)

  expect((await api.post(`pipelines/${id}/disable`)).status()).toBe(200)
  await page.reload()
  await expect(run).toBeDisabled()
  await expect(run).toHaveAccessibleDescription('Pipeline is disabled')
  // A disabled button fails Playwright's hover checks; the real pointer still lands on it.
  await run.hover({ force: true })
  await expect(tip).toHaveText('Pipeline is disabled')

  // #309: aria-disabled, not disabled, so the keyboard still reaches the button, and its reason.
  await page.mouse.move(0, 0)
  await page.keyboard.press('Escape')
  await expect(tip).toHaveCount(0)
  await page.getByText('Disabled', { exact: true }).first().click()
  for (let i = 0; i < 8 && !(await run.evaluate((el) => el === document.activeElement)); i++) {
    await page.keyboard.press('Tab')
  }
  await expect(run).toBeFocused()
  await expect(tip).toHaveText('Pipeline is disabled')
})

// A tooltip sits 6px above its button, over about 20px of the button in the row above, and it
// took that button's clicks. It lets them through, and still stays open with the pointer on it.
test('a tooltip never takes a click meant for the button under it', async ({ page, baseURL }) => {
  const api = await apiAs(baseURL!)
  await createPipeline(api)
  await createPipeline(api)
  await signIn(page)
  await page.goto('/pipelines')

  const runs = page.getByRole('button', { name: /^Run .+ now$/ })
  await runs.nth(1).hover()
  const tip = page.getByTestId('tooltip')
  await expect(tip).toBeVisible()
  const b = (await tip.boundingBox())!
  const above = (await runs.nth(0).boundingBox())!
  // The middle of where the bubble covers the button above.
  const x = (Math.max(b.x, above.x) + Math.min(b.x + b.width, above.x + above.width)) / 2
  const y = (Math.max(b.y, above.y) + Math.min(b.y + b.height, above.y + above.height)) / 2
  expect(y).toBeGreaterThan(above.y)
  const hit = await page.evaluate(
    ([px, py]) => document.elementFromPoint(px, py)?.closest('button')?.getAttribute('aria-label') ?? null,
    [x, y],
  )
  expect(hit).toBe(await runs.nth(0).getAttribute('aria-label'))

  // Still hoverable (WCAG 1.4.13): on the bubble's strip between the rows, over no button, it stays.
  const gapY = b.y + b.height - 2
  expect(gapY).toBeGreaterThan(above.y + above.height)
  await page.mouse.move(b.x + b.width / 2, gapY, { steps: 5 })
  // Past the 100ms grace that would have closed it.
  await page.waitForTimeout(300)
  await expect(tip).toBeVisible()
  await page.mouse.move(0, 0)
  await expect(tip).toHaveCount(0)
})
