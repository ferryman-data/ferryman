import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'
import RouteLabel from './RouteLabel'

const renderLabel = (props: Parameters<typeof RouteLabel>[0]) =>
  render(
    <MemoryRouter>
      <RouteLabel {...props} />
    </MemoryRouter>,
  )

describe('RouteLabel', () => {
  it('names each end by its connection, then where inside it', () => {
    renderLabel({
      from: { connection: 'pg-src', place: 'sales.orders' },
      to: { connection: 'warehouse', place: 'archive.orders' },
    })
    const ends = [...document.querySelectorAll('.route-end')].map((e) => e.textContent)
    expect(ends).toEqual(['pg-src·sales.orders', 'warehouse·archive.orders'])
    expect(screen.getByRole('img', { name: 'to' })).toBeInTheDocument()
  })

  it('links a connection only when given where to', () => {
    renderLabel({
      from: { connection: 'pg-src', place: 'orders', href: '/connections/c1/edit' },
      to: { connection: 'warehouse' },
    })
    expect(screen.getByRole('link', { name: 'pg-src' })).toHaveAttribute('href', '/connections/c1/edit')
    expect(screen.queryByRole('link', { name: 'warehouse' })).toBeNull()
  })

  it('shows a bare connection without a separator', () => {
    renderLabel({ from: { connection: 'pg-src', place: 'orders' }, to: { connection: 'warehouse' } })
    const to = document.querySelectorAll('.route-end')[1]
    expect(to.textContent).toBe('warehouse')
    expect(to.querySelector('.sep')).toBeNull()
  })
})
