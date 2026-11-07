import { fireEvent, render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Layout, { navItemsFor, navSectionsFor } from './Layout'
import * as auth from '../auth/AuthContext'
import contract from '../auth/permissions.contract.json'
import { ToastProvider } from '../toast/ToastContext'

afterEach(() => vi.restoreAllMocks())

const labels = (permissions: string[]) => navItemsFor(permissions).map((n) => n.label)
const ROLE = contract.roles

describe('navItemsFor', () => {
  it('shows a section only to someone who may view it', () => {
    expect(labels(['pipelines:view'])).toEqual(['Overview', 'Pipelines'])
    expect(labels(['connections:view'])).toEqual(['Overview', 'Connections'])
    expect(labels(['runs:view'])).toEqual(['Overview', 'Runs'])
    expect(labels(['users:view'])).toEqual(['Overview', 'Users'])
    expect(labels(['roles:view'])).toEqual(['Overview', 'Roles'])
    expect(labels(['audit:view'])).toEqual(['Overview', 'Audit log'])
    expect(labels(['organization:update'])).toEqual(['Overview', 'Organization'])
  })

  it('offers the organization to whoever may rename it or see its cloud credentials', () => {
    expect(labels(['cloud_credentials:view'])).toEqual(['Overview', 'Organization'])
    expect(labels(['organization:update'])).toEqual(['Overview', 'Organization'])
  })

  it('shows only the overview to someone who may view nothing', () => {
    expect(labels([])).toEqual(['Overview'])
  })

  it('does not treat creating or deleting as permission to see the section', () => {
    expect(labels(['pipelines:create', 'pipelines:delete'])).toEqual(['Overview'])
  })

  it('gives a member the working sections and no admin ones', () => {
    expect(labels(ROLE.MEMBER)).toEqual(['Overview', 'Pipelines', 'Connections', 'Runs'])
  })

  it('gives an admin everything', () => {
    expect(labels(ROLE.ADMIN)).toEqual([
      'Overview',
      'Pipelines',
      'Connections',
      'Runs',
      'Alerts',
      'Audit log',
      'Users',
      'Roles',
      'API keys',
      'Organization',
    ])
  })
})

const sections = (permissions: string[]) =>
  navSectionsFor(permissions).map((s) => [s.name, s.items.map((n) => n.label)])

describe('navSectionsFor', () => {
  it("groups an admin's links under Data, Monitoring, Access and Settings, below Overview", () => {
    expect(sections(ROLE.ADMIN)).toEqual([
      [null, ['Overview']],
      ['Data', ['Pipelines', 'Connections', 'Runs']],
      ['Monitoring', ['Alerts', 'Audit log']],
      ['Access', ['Users', 'Roles', 'API keys']],
      ['Settings', ['Organization']],
    ])
  })

  it('leaves out a section none of whose links the user may see', () => {
    expect(sections(ROLE.MEMBER)).toEqual([
      [null, ['Overview']],
      ['Data', ['Pipelines', 'Connections', 'Runs']],
    ])
    expect(sections(['audit:view'])).toEqual([
      [null, ['Overview']],
      ['Monitoring', ['Audit log']],
    ])
  })
})

describe('Layout sections', () => {
  function shell(permissions: string[]) {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'MEMBER', permissions },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
    } as never)
    return render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
  }

  it("lists each section's links under its heading", () => {
    shell(ROLE.ADMIN)
    const data = screen.getByRole('list', { name: 'Data' })
    expect(
      within(data)
        .getAllByRole('link')
        .map((l) => l.textContent),
    ).toEqual(['Pipelines', 'Connections', 'Runs'])
    expect(screen.getByRole('list', { name: 'Access' })).toBeInTheDocument()
  })

  it('shows no heading for a section the user may see none of', () => {
    shell(ROLE.MEMBER)
    expect(screen.getByRole('list', { name: 'Data' })).toBeInTheDocument()
    for (const name of ['Monitoring', 'Access', 'Settings']) {
      expect(screen.queryByText(name)).toBeNull()
      expect(screen.queryByRole('list', { name })).toBeNull()
    }
  })
})

describe('Layout sign out', () => {
  it('reports a failed sign-out instead of failing silently', async () => {
    // L-28: a rejected logout was an unhandled rejection; the user stayed signed in with
    // no feedback.
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN', permissions: contract.roles.ADMIN },
      loading: false,
      login: vi.fn(),
      logout: vi.fn().mockRejectedValue(new Error('gateway timeout')),
      reload: vi.fn(),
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
      user: {
        id: 'u1',
        email: 'a@b.com',
        tenant_id: 't',
        role: 'ADMIN',
        tenant_name: 'acme',
        permissions: contract.roles.ADMIN,
      },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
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
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN', permissions: contract.roles.ADMIN },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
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
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN', permissions: contract.roles.ADMIN },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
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

describe('Layout mobile menu focus', () => {
  function shell() {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN', permissions: contract.roles.ADMIN },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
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
  const main = () => document.querySelector('main') as HTMLElement
  const sidebarControls = () => [
    ...document.querySelectorAll<HTMLElement>('aside.sidebar a, aside.sidebar button'),
  ]
  const tab = (shift = false) =>
    fireEvent.keyDown(document.activeElement ?? document.body, { key: 'Tab', shiftKey: shift })

  it('keeps the page behind the menu out of reach while it is open', () => {
    shell()
    expect(main().hasAttribute('inert')).toBe(false)
    expect(document.querySelector('.skip-link')?.hasAttribute('inert')).toBe(false)

    fireEvent.click(toggle())
    expect(main().hasAttribute('inert')).toBe(true)
    expect(document.querySelector('.skip-link')?.hasAttribute('inert')).toBe(true)

    fireEvent.keyDown(document, { key: 'Escape' })
    expect(main().hasAttribute('inert')).toBe(false)
  })

  it('wraps Tab from the last control in the menu round to the button', () => {
    shell()
    fireEvent.click(toggle())
    const controls = sidebarControls()
    controls[controls.length - 1].focus()

    tab()

    expect(document.activeElement).toBe(toggle())
  })

  it('wraps Shift+Tab from the button round to the last control in the menu', () => {
    shell()
    fireEvent.click(toggle())
    toggle().focus()

    tab(true)

    const controls = sidebarControls()
    expect(document.activeElement).toBe(controls[controls.length - 1])
  })

  it('leaves Tab alone in the middle of the menu', () => {
    shell()
    fireEvent.click(toggle())
    const before = document.activeElement
    const event = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    document.dispatchEvent(event)

    expect(event.defaultPrevented).toBe(false)
    expect(document.activeElement).toBe(before)
  })

  it('brings focus back into the menu if it has strayed outside it', () => {
    shell()
    fireEvent.click(toggle())
    ;(document.activeElement as HTMLElement).blur()
    document.body.focus()

    tab()

    expect(document.activeElement).toBe(toggle())
  })

  it('does not touch Tab while the menu is closed', () => {
    shell()
    const event = new KeyboardEvent('keydown', { key: 'Tab', bubbles: true, cancelable: true })
    document.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(false)
  })
})

describe('Layout rail', () => {
  // jsdom has no layout, so the rail's width is stubbed: matchMedia answers the rail's query.
  function railShell() {
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: query.includes('min-width: 1024px'),
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: { id: 'u1', email: 'a@b.com', tenant_id: 't', role: 'ADMIN', permissions: contract.roles.ADMIN },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
    } as never)
    return render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
  }
  afterEach(() => vi.unstubAllGlobals())

  it('keeps each link named, and shows the name beside the icon on hover', () => {
    railShell()
    const link = screen.getByRole('link', { name: 'Pipelines' })
    // The name is the link's own text, so it is not repeated as a description.
    expect(link).not.toHaveAttribute('aria-describedby')
    fireEvent.mouseEnter(link.parentElement!)
    expect(document.body.querySelector('.tip-bubble')).toHaveTextContent('Pipelines')
  })

  it('keeps the section names for assistive tech', () => {
    railShell()
    for (const name of ['Data', 'Monitoring', 'Access', 'Settings']) {
      expect(screen.getByRole('list', { name })).toBeInTheDocument()
    }
  })

  it('turns the account actions into named icon buttons', () => {
    railShell()
    expect(screen.getByRole('button', { name: 'Light mode' }).querySelector('svg')).not.toBeNull()
    expect(screen.getByRole('button', { name: 'Sign out' }).querySelector('svg')).not.toBeNull()
  })
})

describe('Layout change password', () => {
  it('opens the dialog from the sidebar footer', () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: {
        id: 'u1',
        email: 'a@b.com',
        tenant_id: 't',
        role: 'MEMBER',
        permissions: contract.roles.MEMBER,
      },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
    } as never)
    render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }))
    expect(screen.getByRole('dialog', { name: 'Change password' })).toBeInTheDocument()
  })

  it('closes the drawer first, and hands focus back to the menu button', () => {
    vi.spyOn(auth, 'useAuth').mockReturnValue({
      user: {
        id: 'u1',
        email: 'a@b.com',
        tenant_id: 't',
        role: 'MEMBER',
        permissions: contract.roles.MEMBER,
      },
      loading: false,
      login: vi.fn(),
      logout: vi.fn(),
      reload: vi.fn(),
    } as never)
    render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    fireEvent.click(screen.getByRole('button', { name: 'Change password' }))
    const toggle = screen.getByRole('button', { name: 'Open menu' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('dialog', { name: 'Change password' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(toggle).toHaveFocus()
  })
})
