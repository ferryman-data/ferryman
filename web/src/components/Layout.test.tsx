import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { MemoryRouter, useNavigate } from 'react-router-dom'
import { afterEach, describe, expect, it, vi } from 'vitest'
import Layout, { navItemsFor, navSectionsFor } from './Layout'
import * as auth from '../auth/AuthContext'
import contract from '../auth/permissions.contract.json'
import { ToastProvider } from '../toast/ToastContext'
import { api, type User } from '../api/client'
import { signInAs } from '../test/signIn'

afterEach(() => vi.restoreAllMocks())

// Renders the shell for a signed-in user (test/signIn); a test that needs sign-out to fail passes
// its own.
function renderShell(
  who: Parameters<typeof signInAs>[0] = 'ADMIN',
  over: Partial<User> = {},
  logout?: () => Promise<void>,
  chooseOrganization?: (id: string) => Promise<void>,
) {
  signInAs(who, over)
  if (logout) vi.mocked(auth.useAuth).mockReturnValue({ ...auth.useAuth(), logout })
  if (chooseOrganization) vi.mocked(auth.useAuth).mockReturnValue({ ...auth.useAuth(), chooseOrganization })
  return render(
    <MemoryRouter>
      <ToastProvider>
        <Layout />
      </ToastProvider>
    </MemoryRouter>,
  )
}

const openAccount = () => fireEvent.click(screen.getByRole('button', { name: /^Account/ }))
const account = () => screen.getByRole('menu', { name: 'Account' })

const labels = (permissions: string[]) => navItemsFor(permissions).map((n) => n.label)
const ROLE = contract.roles

describe('navItemsFor', () => {
  it('shows a section only to someone who may view it', () => {
    expect(labels(['pipelines:view'])).toEqual(['Overview', 'Pipelines', 'Data flow'])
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

  it('offers the Catalog only with both connections:use and pipelines:view', () => {
    expect(labels(['connections:use', 'connections:view'])).not.toContain('Catalog')
    expect(labels(['pipelines:view', 'runs:view'])).not.toContain('Catalog')
    expect(labels(['connections:use', 'connections:view', 'pipelines:view', 'runs:view'])).toContain(
      'Catalog',
    )
  })

  it('does not treat creating or deleting as permission to see the section', () => {
    expect(labels(['pipelines:create', 'pipelines:delete'])).toEqual(['Overview'])
  })

  it('gives a member the working sections and no admin ones', () => {
    expect(labels(ROLE.MEMBER)).toEqual([
      'Overview',
      'Pipelines',
      'Jobs',
      'Connections',
      'Runs',
      'Catalog',
      'Data flow',
    ])
  })

  it('gives an admin everything', () => {
    expect(labels(ROLE.ADMIN)).toEqual([
      'Overview',
      'Pipelines',
      'Jobs',
      'Connections',
      'Runs',
      'Catalog',
      'Data flow',
      'Alerts',
      'Audit log',
      'Users',
      'Roles',
      'Teams',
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
      ['Data', ['Pipelines', 'Jobs', 'Connections', 'Runs', 'Catalog']],
      ['Monitoring', ['Data flow', 'Alerts', 'Audit log']],
      ['Access', ['Users', 'Roles', 'Teams', 'API keys']],
      ['Settings', ['Organization']],
    ])
  })

  it('leaves out a section none of whose links the user may see', () => {
    expect(sections(ROLE.MEMBER)).toEqual([
      [null, ['Overview']],
      ['Data', ['Pipelines', 'Jobs', 'Connections', 'Runs', 'Catalog']],
      ['Monitoring', ['Data flow']],
    ])
    expect(sections(['audit:view'])).toEqual([
      [null, ['Overview']],
      ['Monitoring', ['Audit log']],
    ])
  })
})

describe('Layout sections', () => {
  const shell = (permissions: string[]) => renderShell(permissions)

  it("lists each section's links under its heading", () => {
    shell(ROLE.ADMIN)
    const data = screen.getByRole('list', { name: 'Data' })
    expect(
      within(data)
        .getAllByRole('link')
        .map((l) => l.textContent),
    ).toEqual(['Pipelines', 'Jobs', 'Connections', 'Runs', 'Catalog'])
    expect(screen.getByRole('list', { name: 'Access' })).toBeInTheDocument()
  })

  it('shows no heading for a section the user may see none of', () => {
    shell(ROLE.MEMBER)
    expect(screen.getByRole('list', { name: 'Data' })).toBeInTheDocument()
    for (const name of ['Access', 'Settings']) {
      expect(screen.queryByText(name)).toBeNull()
      expect(screen.queryByRole('list', { name })).toBeNull()
    }
  })
})

describe('Layout sign out', () => {
  it('reports a failed sign-out instead of failing silently', async () => {
    // L-28: a rejected logout was an unhandled rejection; the user stayed signed in with
    // no feedback.
    renderShell('ADMIN', {}, vi.fn().mockRejectedValue(new Error('gateway timeout')))
    openAccount()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Sign out' }))
    expect(await screen.findByText(/Sign out failed: gateway timeout/)).toBeInTheDocument()
  })
})

describe('Layout footer', () => {
  it('names the tenant above the signed-in user', () => {
    // UX-35: the IA spec puts the team in the sidebar footer; it showed only the email.
    renderShell('ADMIN', { tenant_name: 'acme' })
    const who = screen.getByText('acme').closest('.who')
    expect(who?.textContent).toBe('Account: acmea@b.com')
  })

  it('shows only who is signed in and the version, the actions in a menu', () => {
    renderShell('ADMIN', { version: '0.23.0' })
    const footer = document.querySelector('.sidebar-footer') as HTMLElement
    expect(within(footer).getAllByRole('button')).toHaveLength(1)
    expect(footer.textContent).toBe('Account: Acmea@b.comFerryman 0.23.0')
    expect(screen.queryByRole('menu')).toBeNull()

    openAccount()
    expect(
      within(account())
        .getAllByRole('menuitem')
        .map((i) => i.textContent),
    ).toEqual(['New organization', 'Change password', 'Sign out'])
    expect(
      within(within(account()).getByRole('group', { name: 'Theme' }))
        .getAllByRole('menuitemradio')
        .map((i) => [i.textContent, i.getAttribute('aria-checked')]),
    ).toEqual([
      ['System', 'true'],
      ['Light', 'false'],
      ['Dark', 'false'],
    ])
    expect(within(account()).getByRole('menuitem', { name: 'New organization' })).toHaveFocus()
  })

  it('moves through the menu with the arrow keys, round the ends', () => {
    renderShell()
    openAccount()
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowUp' })
    expect(screen.getByRole('menuitem', { name: 'Sign out' })).toHaveFocus()
    fireEvent.keyDown(document.activeElement!, { key: 'ArrowDown' })
    expect(screen.getByRole('menuitem', { name: 'New organization' })).toHaveFocus()
  })

  it('closes on Escape and on Tab, with focus back on its button', () => {
    renderShell()
    for (const key of ['Escape', 'Tab']) {
      openAccount()
      fireEvent.keyDown(document.activeElement!, { key })
      expect(screen.queryByRole('menu')).toBeNull()
      expect(screen.getByRole('button', { name: /^Account/ })).toHaveFocus()
    }
  })

  const TWO = [
    { id: 't1', name: 'Acme' },
    { id: 't2', name: 'Harbor' },
  ]

  it('offers no switcher to someone in one organization', () => {
    renderShell()
    openAccount()
    expect(within(account()).queryByRole('group', { name: 'Switch organization' })).toBeNull()
  })

  it('starts the menu with the organizations of someone in several, the current one checked', () => {
    renderShell('ADMIN', { organizations: TWO })
    openAccount()
    const group = within(account()).getByRole('group', { name: 'Switch organization' })
    const rows = within(group).getAllByRole('menuitemradio')
    expect(rows.map((r) => [r.textContent, r.getAttribute('aria-checked')])).toEqual([
      ['Acme', 'true'],
      ['Harbor', 'false'],
    ])
    expect(rows[0]).toHaveFocus()
  })

  it('switches to the organization chosen, and not to the one already open', async () => {
    const choose = vi.fn().mockResolvedValue(undefined)
    renderShell('ADMIN', { organizations: TWO }, undefined, choose)
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Acme' }))
    expect(choose).not.toHaveBeenCalled()
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Harbor' }))
    expect(choose).toHaveBeenCalledWith('t2')
    expect(screen.queryByRole('menu')).toBeNull()
  })

  it('says so when a switch fails', async () => {
    const refused = vi.fn().mockRejectedValue(new Error('Organization not found'))
    renderShell('ADMIN', { organizations: TWO }, undefined, refused)
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Harbor' }))
    expect(
      await screen.findByText('Could not switch organization: Organization not found'),
    ).toBeInTheDocument()
  })

  it('offers New organization only to someone who may create one', () => {
    renderShell('MEMBER')
    openAccount()
    expect(screen.queryByRole('menuitem', { name: 'New organization' })).toBeNull()
  })

  it('creates an organization from the menu and switches to it', async () => {
    const choose = vi.fn().mockResolvedValue(undefined)
    renderShell('ADMIN', {}, undefined, choose)
    const create = vi.spyOn(api, 'createOrganization').mockResolvedValue({ id: 't9', name: 'Harbor' })
    openAccount()
    fireEvent.click(screen.getByRole('menuitem', { name: 'New organization' }))
    const dialog = screen.getByRole('dialog', { name: 'New organization' })
    fireEvent.change(within(dialog).getByLabelText('Name *'), { target: { value: ' Harbor ' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create organization' }))
    await waitFor(() => expect(choose).toHaveBeenCalledWith('t9'))
    expect(create).toHaveBeenCalledWith('Harbor')
    expect(screen.getByText('Harbor created. You are its Admin.')).toBeInTheDocument()
  })

  it('closes the dialog once the organization is made, even when the switch to it fails', async () => {
    // It stayed open and busy, with nothing to press (Copilot's review of #535).
    const choose = vi.fn().mockRejectedValue(new Error('offline'))
    renderShell('ADMIN', {}, undefined, choose)
    vi.spyOn(api, 'createOrganization').mockResolvedValue({ id: 't9', name: 'Harbor' })
    openAccount()
    fireEvent.click(screen.getByRole('menuitem', { name: 'New organization' }))
    const dialog = screen.getByRole('dialog', { name: 'New organization' })
    fireEvent.change(within(dialog).getByLabelText('Name *'), { target: { value: 'Harbor' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create organization' }))
    expect(await screen.findByText('Could not switch organization: offline')).toBeInTheDocument()
    expect(screen.queryByRole('dialog', { name: 'New organization' })).toBeNull()
  })

  it('keeps a refused name in the dialog, with the reason', async () => {
    renderShell('ADMIN')
    vi.spyOn(api, 'createOrganization').mockRejectedValue(
      new Error('An organization named Acme already exists'),
    )
    openAccount()
    fireEvent.click(screen.getByRole('menuitem', { name: 'New organization' }))
    const dialog = screen.getByRole('dialog', { name: 'New organization' })
    fireEvent.change(within(dialog).getByLabelText('Name *'), { target: { value: 'Acme' } })
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create organization' }))
    expect(await within(dialog).findByRole('alert')).toHaveTextContent('already exists')
    expect(within(dialog).getByLabelText('Name *')).toHaveValue('Acme')
  })

  it('closes when a choice is made', () => {
    renderShell()
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Light' }))
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.getByRole('button', { name: /^Account/ })).toHaveAttribute('aria-expanded', 'false')
  })

  it('keeps a chosen theme with the account', () => {
    renderShell()
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Light' }))
    expect(auth.useAuth().chooseTheme).toHaveBeenCalledWith('light')
  })

  it('keeps the marked theme too when it is chosen', () => {
    // Review of #538: System is marked for an account that has chosen nothing, and choosing it
    // sent nothing, so a browser holding Light could still set the account to Light; nor could
    // a choice whose save failed be sent again.
    renderShell()
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'System' }))
    expect(auth.useAuth().chooseTheme).toHaveBeenCalledWith('system')
  })

  it('says so when a theme was shown but not kept with the account', async () => {
    signInAs('ADMIN')
    vi.mocked(auth.useAuth).mockReturnValue({
      ...auth.useAuth(),
      chooseTheme: vi.fn().mockRejectedValue(new Error('gateway timeout')),
    })
    render(
      <MemoryRouter>
        <ToastProvider>
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    openAccount()
    fireEvent.click(screen.getByRole('menuitemradio', { name: 'Dark' }))
    expect(await screen.findByText(/could not be saved to your account: gateway timeout/)).toBeInTheDocument()
  })
})

describe('Layout version', () => {
  it('shows the version the deployment runs, as the API gave it', () => {
    renderShell('ADMIN', { version: '0.23.0' })
    expect(screen.getByText('Ferryman 0.23.0')).toHaveClass('version')
  })
})

describe('Layout skip link', () => {
  it('offers a skip link to the main content as the first stop', () => {
    // UX-04: seven tab stops (nav, theme toggle, sign out) came before the content on
    // every page.
    const { container } = renderShell()
    const first = container.querySelector('a, button') as HTMLAnchorElement
    expect(first).toHaveTextContent('Skip to content')
    expect(first.getAttribute('href')).toBe('#main')
    expect(container.querySelector('main#main')).not.toBeNull()
  })
})

describe('Layout mobile menu', () => {
  const shell = () => renderShell()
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

  it('gives focus to the page a menu link opens, and titles it', () => {
    // #308: the drawer closed and hid the focused link, so focus fell to the document, and every
    // page was titled "Ferryman".
    shell()
    expect(document.title).toBe('Overview · Ferryman')
    fireEvent.click(toggle())
    fireEvent.click(screen.getByRole('link', { name: 'Pipelines' }))

    expect(sidebar().classList.contains('open')).toBe(false)
    expect(document.activeElement).toBe(screen.getByRole('main'))
    expect(document.title).toBe('Pipelines · Ferryman')
  })

  it('stays closed when Back and Forward return to the path it was opened on', () => {
    // Review of #357: kept as "open on this path", it opened again by itself on Forward, made
    // the page inert and took focus into the menu.
    signInAs('ADMIN')
    let go: (delta: number) => void = () => {}
    const Nav = () => {
      const navigate = useNavigate()
      go = (delta) => navigate(delta)
      return null
    }
    render(
      <MemoryRouter initialEntries={['/', '/pipelines']} initialIndex={1}>
        <ToastProvider>
          <Nav />
          <Layout />
        </ToastProvider>
      </MemoryRouter>,
    )
    fireEvent.click(toggle())
    expect(sidebar().classList.contains('open')).toBe(true)

    act(() => go(-1))
    expect(sidebar().classList.contains('open')).toBe(false)
    act(() => go(1))

    expect(document.title).toBe('Pipelines · Ferryman')
    expect(sidebar().classList.contains('open')).toBe(false)
    expect(screen.getByRole('main').hasAttribute('inert')).toBe(false)
  })

  it('gives the title back when the shell goes, as on sign-out', () => {
    // Review of #357: the sign-in form kept the title of the section last open.
    const { unmount } = shell()
    expect(document.title).toBe('Overview · Ferryman')
    unmount()
    expect(document.title).toBe('Ferryman')
  })

  it('does not answer Escape while closed', () => {
    shell()
    const before = document.activeElement
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(document.activeElement).toBe(before)
  })

  it('keeps the account button in the menu', () => {
    shell()
    expect(sidebar().contains(screen.getByRole('button', { name: /^Account/ }))).toBe(true)
  })

  it('leaves the drawer open when Escape closes the account menu', () => {
    shell()
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    openAccount()
    fireEvent.keyDown(document.activeElement!, { key: 'Escape' })
    expect(screen.queryByRole('menu')).toBeNull()
    expect(screen.getByRole('button', { name: 'Close menu' })).toHaveAttribute('aria-expanded', 'true')
  })
})

describe('Layout mobile menu focus', () => {
  const shell = () => renderShell()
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
      matches: query.includes('1024px <= width'),
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
    return renderShell()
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

  it('turns the account button into one named icon button, whose menu says whose it is', () => {
    railShell()
    const button = screen.getByRole('button', { name: 'Account' })
    expect(button.querySelector('svg')).not.toBeNull()
    fireEvent.click(button)
    expect(account().querySelector('.account-menu-who')?.textContent).toBe('Acmea@b.com')
    expect(within(account()).getAllByRole('menuitem')).toHaveLength(3)
    expect(within(account()).getAllByRole('menuitemradio')).toHaveLength(3)
  })
})

describe('Layout collapse handle', () => {
  // jsdom has no layout: matchMedia answers only the queries a test names.
  const widths = (...matching: string[]) =>
    vi.stubGlobal('matchMedia', (query: string) => ({
      matches: matching.some((m) => query.includes(m)),
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
    }))
  const sidebar = () => document.querySelector('aside.sidebar') as HTMLElement
  // jsdom has no transitions: the end of the fold's slide is sent by hand.
  const slid = () => fireEvent.transitionEnd(sidebar(), { propertyName: 'width' })
  afterEach(() => {
    vi.unstubAllGlobals()
    localStorage.clear()
  })

  it('folds the sidebar into its rail and back, and says which it will do', () => {
    renderShell()
    const handle = screen.getByRole('button', { name: 'Collapse sidebar' })
    expect(handle).toHaveAttribute('aria-expanded', 'true')
    expect(handle).toHaveAttribute('aria-controls', 'sidebar')
    expect(sidebar()).not.toHaveClass('rail')

    fireEvent.click(handle)
    slid()
    expect(sidebar()).toHaveClass('rail')
    const expand = screen.getByRole('button', { name: 'Expand sidebar' })
    expect(expand).toHaveAttribute('aria-expanded', 'false')
    // Folded, a link is only its icon: its name shows in a tooltip, as in the rail below 1280px.
    fireEvent.mouseEnter(screen.getByRole('link', { name: 'Pipelines' }).parentElement!)
    expect(document.body.querySelector('.tip-bubble')).toHaveTextContent('Pipelines')

    fireEvent.click(expand)
    expect(sidebar()).not.toHaveClass('rail')
  })

  it('slides the fold, and lays the rail out only once the slide has ended', () => {
    renderShell()
    fireEvent.click(screen.getByRole('button', { name: 'Collapse sidebar' }))
    // The width goes at once, and slides; the full sidebar is cut by its edge on the way.
    expect(sidebar()).toHaveClass('narrow', 'folding')
    expect(sidebar()).not.toHaveClass('rail')
    expect(screen.getByRole('button', { name: 'Expand sidebar' })).toBeInTheDocument()
    // Another property's transition, or one of a link's, is not the fold's end.
    fireEvent.transitionEnd(sidebar(), { propertyName: 'background-color' })
    fireEvent.transitionEnd(screen.getByRole('link', { name: 'Pipelines' }), { propertyName: 'width' })
    expect(sidebar()).not.toHaveClass('rail')

    slid()
    expect(sidebar()).toHaveClass('narrow', 'rail')
    expect(sidebar()).not.toHaveClass('folding')

    // Unfolding drops the rail's layout at once, and slides open.
    fireEvent.click(screen.getByRole('button', { name: 'Expand sidebar' }))
    expect(sidebar()).toHaveClass('folding')
    expect(sidebar()).not.toHaveClass('narrow')
    expect(sidebar()).not.toHaveClass('rail')
    slid()
    expect(sidebar()).not.toHaveClass('folding')
  })

  it('folds at once when the browser asks for reduced motion, since nothing will slide', () => {
    widths('prefers-reduced-motion')
    renderShell()
    fireEvent.click(screen.getByRole('button', { name: 'Collapse sidebar' }))
    expect(sidebar()).toHaveClass('narrow', 'rail')
    expect(sidebar()).not.toHaveClass('folding')
  })

  it('lays out a remembered fold at once, with no slide', () => {
    localStorage.setItem('dr-sidebar:u1', 'collapsed')
    renderShell()
    expect(sidebar()).toHaveClass('narrow', 'rail')
    expect(sidebar()).not.toHaveClass('folding')
  })

  it('remembers the choice for the user, in the browser', () => {
    const first = renderShell()
    fireEvent.click(screen.getByRole('button', { name: 'Collapse sidebar' }))
    expect(localStorage.getItem('dr-sidebar:u1')).toBe('collapsed')
    first.unmount()

    renderShell()
    expect(sidebar()).toHaveClass('rail')
    fireEvent.click(screen.getByRole('button', { name: 'Expand sidebar' }))
    expect(localStorage.getItem('dr-sidebar:u1')).toBeNull()
  })

  it('is not offered where the sidebar is a rail or a drawer already', () => {
    widths('1024px <= width')
    const rail = renderShell()
    expect(screen.queryByRole('button', { name: /sidebar/i })).toBeNull()
    expect(sidebar()).toHaveClass('rail')
    rail.unmount()

    widths('(width < 1024px)')
    renderShell()
    expect(screen.queryByRole('button', { name: /sidebar/i })).toBeNull()
    // A folded choice never turns the drawer into a rail.
    expect(sidebar()).not.toHaveClass('rail')
  })
})

describe('Layout change password', () => {
  it('opens the dialog from the sidebar footer', () => {
    renderShell('MEMBER')
    openAccount()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Change password' }))
    expect(screen.getByRole('dialog', { name: 'Change password' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(screen.getByRole('button', { name: /^Account/ })).toHaveFocus()
  })

  it('closes the drawer first, and hands focus back to the menu button', () => {
    renderShell('MEMBER')
    fireEvent.click(screen.getByRole('button', { name: 'Open menu' }))
    openAccount()
    fireEvent.click(screen.getByRole('menuitem', { name: 'Change password' }))
    const toggle = screen.getByRole('button', { name: 'Open menu' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('dialog', { name: 'Change password' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))
    expect(toggle).toHaveFocus()
  })
})
