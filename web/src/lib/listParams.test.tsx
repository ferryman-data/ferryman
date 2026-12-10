import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, useLocation } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import { useListParams } from './listParams'

const at = (entry: string) =>
  renderHook(() => ({ url: useListParams(), search: useLocation().search }), {
    wrapper: ({ children }: { children: ReactNode }) => (
      <MemoryRouter initialEntries={[entry]}>{children}</MemoryRouter>
    ),
  })

describe('useListParams (#285)', () => {
  it('reads the page, the size and a filter from the address', () => {
    const { result } = at('/runs?status=FAILED&page=3&size=50')
    expect(result.current.url.page).toBe(3)
    expect(result.current.url.pageSize).toBe(50)
    expect(result.current.url.get('status')).toBe('FAILED')
    expect(result.current.url.get('pipeline')).toBe('')
  })

  it.each(['0', '-2', '2.5', 'two', ''])('takes page=%s as the first page', (page) => {
    expect(at(`/runs?page=${page}`).result.current.url.page).toBe(1)
  })

  it.each(['1000000000000000000000', '9'.repeat(400)])(
    'takes a page too large to count to as the first page',
    (page) => {
      // Review of #364: all digits, but its offset was sent as "1e+22" and the list failed to load.
      expect(at(`/runs?page=${page}`).result.current.url.page).toBe(1)
    },
  )

  it('keeps a large page that is still a whole number', () => {
    expect(at('/runs?page=123456789').result.current.url.page).toBe(123456789)
  })

  it('takes a size that is not offered as the default', () => {
    expect(at('/runs?size=7').result.current.url.pageSize).toBe(15)
  })

  it('writes a change, and never a default', () => {
    const { result } = at('/runs')
    act(() => result.current.url.set({ status: 'FAILED', page: 2, size: 25 }))
    expect(result.current.search).toBe('?status=FAILED&page=2&size=25')
    act(() => result.current.url.set({ status: '', page: 1, size: 15 }))
    expect(result.current.search).toBe('')
  })

  it('keeps what a change does not name', () => {
    const { result } = at('/runs?status=FAILED&pipeline=p1&page=4')
    act(() => result.current.url.set({ pipeline: null, page: null }))
    expect(result.current.search).toBe('?status=FAILED')
  })
})
