import { request } from '@playwright/test'
import { apiAs, expect, signIn, test, uid } from './fixtures'

// Each spec changes the password of a user it makes, never a seeded one, which every other spec
// signs in with.
async function newUser(baseURL: string) {
  const admin = await apiAs(baseURL)
  const who = { email: `${uid('e2e-pw')}@e2e.dev`, password: 'e2e-first-password' }
  const created = await admin.post('users', { data: { ...who, role: 'MEMBER' } })
  expect(created.status(), await created.text()).toBe(201)
  return who
}

// Whether a password signs in, asked of the API on a client of its own.
async function signsIn(baseURL: string, who: { email: string; password: string }) {
  const client = await request.newContext({
    baseURL: `${baseURL}/api/`,
    extraHTTPHeaders: { 'X-Requested-With': 'XMLHttpRequest' },
  })
  return (await client.post('auth/login', { data: who })).status() === 200
}

test('changing your own password ends every session, this one too, and the new one signs in', async ({
  page,
  baseURL,
}) => {
  const who = await newUser(baseURL!)
  const changed = { ...who, password: 'e2e-second-password' }
  // A second session, elsewhere: it ends with the change as well.
  const elsewhere = await apiAs(baseURL!, who)
  expect((await elsewhere.get('me')).status()).toBe(200)

  await signIn(page, who)
  await page.getByRole('button', { name: /^Account/ }).click()
  await page.getByRole('menuitem', { name: 'Change password' }).click()
  const dialog = page.getByRole('dialog', { name: 'Change password' })
  await dialog.getByLabel('Current password').fill(who.password)
  await dialog.getByLabel(/^New password/).fill(changed.password)
  await dialog.getByLabel('Confirm new password').fill(changed.password)
  await dialog.getByRole('button', { name: 'Change password' }).click()

  // Signed out here, saying why, on the sign-in form.
  await expect(page.getByText('Your password was changed. Sign in with the new one.')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Sign in' })).toBeVisible()
  expect((await elsewhere.get('me')).status()).toBe(401)
  expect(await signsIn(baseURL!, who)).toBe(false)

  await page.getByLabel('Email').fill(changed.email)
  await page.getByLabel('Password').fill(changed.password)
  await page.getByRole('button', { name: 'Sign in' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Overview' })).toBeVisible()
})

test("an admin's reset ends the user's sessions, and only the new password signs in", async ({
  page,
  baseURL,
}) => {
  const who = await newUser(baseURL!)
  const reset = { ...who, password: 'e2e-reset-password' }
  const theirs = await apiAs(baseURL!, who)
  expect((await theirs.get('me')).status()).toBe(200)

  await signIn(page)
  await page.goto('/admin/users')
  await page.getByRole('button', { name: `Reset password for ${who.email}` }).click()
  const dialog = page.getByRole('dialog', { name: 'Reset password' })
  await expect(dialog).toContainText(`${who.email} will be signed out everywhere`)
  await dialog.getByLabel(/^New password/).fill(reset.password)
  await dialog.getByLabel('Confirm new password').fill(reset.password)
  await dialog.getByRole('button', { name: 'Reset password' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('status').filter({ hasText: `${who.email}: password reset` })).toBeVisible()

  expect((await theirs.get('me')).status()).toBe(401)
  expect(await signsIn(baseURL!, who)).toBe(false)
  expect(await signsIn(baseURL!, reset)).toBe(true)
})
