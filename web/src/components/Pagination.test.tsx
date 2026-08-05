import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import Pagination from './Pagination'

const setup = (over: Partial<Parameters<typeof Pagination>[0]> = {}) => {
  const onPage = vi.fn()
  const onPageSize = vi.fn()
  render(
    <Pagination
      page={1}
      pageSize={25}
      total={1455}
      onPage={onPage}
      onPageSize={onPageSize}
      {...over}
    />,
  )
  return { onPage, onPageSize }
}

describe('Pagination', () => {
  it('shows the current row range and page count', () => {
    setup()
    expect(screen.getByText('1–25 of 1455')).toBeTruthy()
    expect(screen.getByText('1 / 59')).toBeTruthy()
  })

  it('disables First/Prev on the first page and Next/Last on the last', () => {
    const { onPage } = setup()
    expect(screen.getByRole('button', { name: 'First' }).hasAttribute('disabled')).toBe(true)
    expect(screen.getByRole('button', { name: 'Prev' }).hasAttribute('disabled')).toBe(true)

    fireEvent.click(screen.getByRole('button', { name: 'Last' }))
    expect(onPage).toHaveBeenCalledWith(59)
  })

  it('disables everything when there is nothing to page', () => {
    setup({ total: 0 })
    expect(screen.getByText('0 of 0')).toBeTruthy()
    for (const name of ['First', 'Prev', 'Next', 'Last']) {
      expect(screen.getByRole('button', { name }).hasAttribute('disabled')).toBe(true)
    }
  })

  it('reports a page-size change', () => {
    const { onPageSize } = setup()
    fireEvent.click(screen.getByRole('combobox', { name: 'Rows per page' }))
    fireEvent.click(screen.getByRole('option', { name: '100' }))
    expect(onPageSize).toHaveBeenCalledWith(100)
  })

  it('clamps the range on a partial last page', () => {
    setup({ page: 59, total: 1455 })
    expect(screen.getByText('1451–1455 of 1455')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Next' }).hasAttribute('disabled')).toBe(true)
  })
})
