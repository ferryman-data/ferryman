import { fireEvent, render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Layout, { navItemsFor } from './Layout'
import * as auth from '../auth/AuthContext'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

describe('navItemsFor', () => {
  it('adds the Admin entry only for admins', () => {
    expect(navItemsFor('ADMIN').map((n) => n.label)).toContain('Admin')
    expect(navItemsFor('MEMBER').map((n) => n.label)).not.toContain('Admin')
    expect(navItemsFor(undefined).map((n) => n.label)).not.toContain('Admin')
  })

  it('always includes the core sections', () => {
    expect(navItemsFor('MEMBER').map((n) => n.label)).toEqual([
      'Overview',
      'Pipelines',
      'Connections',
      'Runs',
    ])
  })
})

describe('Layout sign out', () => {
  it('reports a failed sign-out instead of failing silently', async () => {
    // L-28: a rejected logout was an unhandled rejection; the user stayed signed in with
    // no feedback.
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN' },
      loading: false,
      login: vi.fn(),
      logout: vi.fn().mockRejectedValue(new Error('gateway timeout')),
    } as never)
    render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByText('Sign out'))
    expect(await screen.findByText(/Sign out failed: gateway timeout/)).toBeInTheDocument()
  })
})

describe('Layout footer', () => {
  it('names the tenant above the signed-in user', () => {
    // UX-35: the IA spec puts the team in the sidebar footer; it showed only the email.
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN', tenant_name: 'acme' },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
    } as never)
    render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    const who = screen.getByText('acme').closest('.who')
    expect(who?.textContent).toBe('acmea@b.com')
  })
})

describe('Layout skip link', () => {
  it('offers a skip link to the main content as the first stop', () => {
    // UX-04: seven tab stops (nav, theme toggle, sign out) came before the content on
    // every page.
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN' },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
    } as never)
    const { container } = render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    const first = container.querySelector('a, button') as HTMLAnchorElement
    expect(first).toHaveTextContent('Skip to content')
    expect(first.getAttribute('href')).toBe('#main')
    expect(container.querySelector('main#main')).not.toBeNull()
  })
})

describe('Layout mobile menu', () => {
  function shell() {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN' },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
    } as never)
    return render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
  }
  const toggle = () => screen.getByRole('button', { name: /menu/i })
  const sidebar = () => document.querySelector('aside.sidebar') as HTMLElement

  it('has a menu button, closed, that points at the sidebar', () => {
    shell()
    expect(toggle().getAttribute('aria-label')).toBe('Open menu')
    expect(toggle().getAttribute('aria-expanded')).toBe('false')
    expect(toggle().getAttribute('aria-controls')).toBe(sidebar().id)
    expect(sidebar().id).not.toBe('')
    expect(sidebar().classList.contains('open')).toBe(false)
    expect(document.querySelector('.sidebar-backdrop')).toBeNull()
  })

  it('opens the sidebar, and the button then offers to close it', () => {
    shell()
    fireEvent.click(toggle())

    expect(toggle().getAttribute('aria-label')).toBe('Close menu')
    expect(toggle().getAttribute('aria-expanded')).toBe('true')
    expect(sidebar().classList.contains('open')).toBe(true)
    expect(document.querySelector('.sidebar-backdrop')).not.toBeNull()
  })

  it('moves focus into the menu when it opens', () => {
    shell()
    fireEvent.click(toggle())
    expect(document.activeElement).toBe(screen.getByRole('link', { name: 'Overview' }))
  })

  it('closes on the backdrop', () => {
    shell()
    fireEvent.click(toggle())
    fireEvent.click(document.querySelector('.sidebar-backdrop') as HTMLElement)

    expect(sidebar().classList.contains('open')).toBe(false)
    expect(toggle().getAttribute('aria-expanded')).toBe('false')
  })

  it('closes on Escape and gives focus back to the button', () => {
    shell()
    fireEvent.click(toggle())
    fireEvent.keyDown(document, { key: 'Escape' })

    expect(sidebar().classList.contains('open')).toBe(false)
    expect(document.activeElement).toBe(toggle())
  })

  it('closes once a destination is chosen', () => {
    shell()
    fireEvent.click(toggle())
    fireEvent.click(screen.getByRole('link', { name: 'Pipelines' }))

    expect(sidebar().classList.contains('open')).toBe(false)
  })

  it('does not answer Escape while closed', () => {
    shell()
    const before = document.activeElement
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.activeElement).toBe(before)
  })

  it('keeps the account actions in the menu', () => {
    shell()
    expect(sidebar().contains(screen.getByText('Sign out'))).toBe(true)
    expect(sidebar().contains(screen.getByText('Light mode'))).toBe(true)
  })
})
