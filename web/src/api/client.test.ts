import { afterEach, describe, expect, it, vi } from 'vitest'
import { api } from './client'

afterEach(() => vi.restoreAllMocks())

function mockFetch(status: number, json: unknown) {
  return vi.fn().mockResolvedValue({
    ok: status >= 200 && status < 300,
    status,
    statusText: 'status',
    json: async () => json,
  } as Response)
}

describe('api client', () => {
  it('login posts credentials to /api/auth/login with cookies included', async () => {
    const f = mockFetch(200, { id: '1', email: 'a@b.com', tenant_id: 't' })
    vi.stubGlobal('fetch', f)

    const user = await api.login('a@b.com', 'pw')

    expect(user.email).toBe('a@b.com')
    const [url, opts] = f.mock.calls[0]
    expect(url).toBe('/api/auth/login')
    expect(opts.method).toBe('POST')
    expect(opts.credentials).toBe('include')
    expect(JSON.parse(opts.body)).toEqual({ email: 'a@b.com', password: 'pw' })
  })

  it('throws ApiError carrying the server detail on failure', async () => {
    vi.stubGlobal('fetch', mockFetch(401, { detail: 'Invalid email or password' }))
    await expect(api.login('x', 'y')).rejects.toMatchObject({
      status: 401,
      message: 'Invalid email or password',
    })
  })
})
