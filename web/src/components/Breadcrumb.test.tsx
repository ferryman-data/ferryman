import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { MemoryRouter } from 'react-router-dom'
import Breadcrumb from './Breadcrumb'

describe('Breadcrumb', () => {
  it('links every crumb that has a target and marks the last as the current page', () => {
    render(
      <MemoryRouter>
        <Breadcrumb
          trail={[
            { label: 'Pipelines', to: '/pipelines' },
            { label: 'orders', to: '/pipelines/p1' },
            { label: 'Edit' },
          ]}
        />
      </MemoryRouter>,
    )
    const heading = screen.getByRole('heading', { level: 1 })
    expect(heading.textContent).toBe('Pipelines/orders/Edit')
    expect(screen.getByRole('link', { name: 'Pipelines' })).toHaveAttribute('href', '/pipelines')
    expect(screen.getByRole('link', { name: 'orders' })).toHaveAttribute('href', '/pipelines/p1')
    expect(screen.getByText('Edit')).toHaveAttribute('aria-current', 'page')
  })
})
