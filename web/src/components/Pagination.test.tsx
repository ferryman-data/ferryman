import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import Pagination from './Pagination'

const setup = (over: Partial<Parameters<typeof Pagination>[0]> = {}) => {
  const onPage = vi.fn()
  const onPageSize = vi.fn()
  render(<Pagination page={1} pageSize={25} total={1455} onPage={onPage} onPageSize={onPageSize} {...over} />)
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

  it('offers no paging when there is one page or none: four dead buttons say nothing', () => {
    setup({ total: 0 })
    expect(screen.getByText('0 of 0')).toBeTruthy()
    for (const name of ['First', 'Prev', 'Next', 'Last']) {
      expect(screen.queryByRole('button', { name })).toBeNull()
    }
    // The page size stays: it is how a long list is put on one page in the first place.
    expect(screen.getByRole('combobox', { name: 'Rows per page' })).toBeInTheDocument()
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

describe('Pagination when the page is past the end', () => {
  it('moves to the last page that exists', () => {
    // A filter or a cancel can shrink the result under a deep page: the table was empty and
    // the label read "21–15 of 15".
    const onPage = vi.fn()
    render(<Pagination page={3} pageSize={10} total={15} onPage={onPage} onPageSize={() => {}} />)
    expect(onPage).toHaveBeenCalledWith(2)
  })

  it('leaves a valid page alone', () => {
    const onPage = vi.fn()
    render(<Pagination page={2} pageSize={10} total={15} onPage={onPage} onPageSize={() => {}} />)
    expect(onPage).not.toHaveBeenCalled()
  })

  it('does not move while there are no rows to page', () => {
    const onPage = vi.fn()
    render(<Pagination page={1} pageSize={10} total={0} onPage={onPage} onPageSize={() => {}} />)
    expect(onPage).not.toHaveBeenCalled()
  })
})
