import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, onUnauthorized } from './client'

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

  it('marks every request with the header the API requires against cross-site posts', async () => {
    // L-11: the API refuses a state-changing request without X-Requested-With.
    const f = mockFetch(200, {})
    vi.stubGlobal('fetch', f)
    await api.logout()
    await api.me()
    for (const [, opts] of f.mock.calls) {
      expect(opts.headers['X-Requested-With']).toBe('XMLHttpRequest')
    }
  })

  it('throws ApiError carrying the server detail on failure', async () => {
    vi.stubGlobal('fetch', mockFetch(401, { detail: 'Invalid email or password' }))
    await expect(api.login('x', 'y')).rejects.toMatchObject({
      status: 401,
      message: 'Invalid email or password',
    })
  })

  it('has words for a failure that brings none, as over HTTP/2', async () => {
    const failing = (status: number, json: () => Promise<unknown>) =>
      vi.stubGlobal(
        'fetch',
        vi.fn().mockResolvedValue({ ok: false, status, statusText: '', json } as Response),
      )
    failing(502, async () => JSON.parse('<html>'))
    await expect(api.me()).rejects.toMatchObject({ message: "The API can't be reached (HTTP 502)" })
    failing(418, async () => ({ detail: '' }))
    await expect(api.me()).rejects.toMatchObject({ message: 'The server gave no reason (HTTP 418)' })
  })

  it('turns a FastAPI validation error list into readable text', async () => {
    // M-23: detail is an array for 422s, and new Error(array) rendered "[object Object]".
    vi.stubGlobal(
      'fetch',
      mockFetch(422, {
        detail: [
          { loc: ['path', 'pipeline_id'], msg: 'Input should be a valid UUID', type: 'uuid_parsing' },
          { loc: ['body', 'name'], msg: 'Field required', type: 'missing' },
        ],
      }),
    )
    await expect(api.getPipeline('abc')).rejects.toMatchObject({
      status: 422,
      message: 'pipeline_id: Input should be a valid UUID; name: Field required',
    })
  })

  it('reports a 401 so the app can drop a session the server no longer accepts', async () => {
    const handler = vi.fn()
    const unsubscribe = onUnauthorized(handler)
    vi.stubGlobal('fetch', mockFetch(401, { detail: 'Not authenticated' }))
    await expect(api.listPipelines()).rejects.toMatchObject({ status: 401 })
    expect(handler).toHaveBeenCalledTimes(1)

    await expect(api.login('a@b.com', 'wrong')).rejects.toMatchObject({ status: 401 })
    expect(handler).toHaveBeenCalledTimes(1) // a wrong password is not a lost session
    unsubscribe()
  })
})
