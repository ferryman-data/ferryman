import { ADMIN, MEMBER, expect, signIn, test } from './fixtures'

const ADMIN_ONLY = ['Users', 'Roles', 'Alerts', 'API keys', 'Audit log', 'Processes', 'Organization']

test('an admin signs in, sees every section and signs out', async ({ page }) => {
  await signIn(page, ADMIN)
  const nav = page.getByRole('navigation')
  for (const section of ['Overview', 'Pipelines', 'Connections', 'Runs', ...ADMIN_ONLY])
    await expect(nav.getByRole('link', { name: section })).toBeVisible()

  await page.getByRole('button', { name: /^Account/ }).click()
  await page.getByRole('menuitem', { name: 'Sign out' }).click()
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
  // The session is gone, not only the screen: a protected page sends us back to sign in.
  await page.goto('/pipelines')
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
})

test('a member sees no admin section, and an admin page explains instead of opening', async ({ page }) => {
  await signIn(page, MEMBER)
  const nav = page.getByRole('navigation')
  await expect(nav.getByRole('link', { name: 'Pipelines' })).toBeVisible()
  for (const section of ADMIN_ONLY) await expect(nav.getByRole('link', { name: section })).toHaveCount(0)

  await page.goto('/admin/users')
  await expect(page.getByRole('heading', { level: 1, name: 'No access' })).toBeVisible()
  await expect(page.getByRole('heading', { level: 1, name: 'Users' })).toHaveCount(0)
})

test('a wrong password is refused with a message', async ({ page }) => {
  await page.goto('/')
  await page.getByLabel('Email').fill(ADMIN.email)
  await page.getByLabel('Password').fill('not-the-password')
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByText('Invalid email or password')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
})

test('a deep link survives signing in', async ({ page }) => {
  await page.goto('/runs')
  await page.getByLabel('Email').fill(ADMIN.email)
  await page.getByLabel('Password').fill(ADMIN.password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Runs' })).toBeVisible()
})
