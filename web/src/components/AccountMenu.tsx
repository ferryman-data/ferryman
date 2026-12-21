import { useCallback, useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { createPortal } from 'react-dom'
import { BACKGROUND_CHOICES, type Background } from '../background'
import { useLeave } from '../lib/useLeave'
import { THEME_CHOICES, type ThemeChoice } from '../theme'
import Tooltip, { FullText } from './Tooltip'
import { useAnchoredList } from './useAnchoredList'

// Taller than a Select's list may grow, so Sign out, its last row, is never reached only by
// scrolling. Still never taller than the room above its button.
const MENU_MAX_HEIGHT = 560
const CHECK_ICON = 'M5 12.5l4.5 4.5L19 7.5'
const ACCOUNT_ICON = 'M9 8a3 3 0 1 0 6 0 3 3 0 1 0-6 0M5 19c0-3 3-5 7-5s7 2 7 5'

export interface AccountAction {
  label: string
  // The path of its icon, drawn as the menu's links are.
  d: string
  run: () => void
}

interface Props {
  organization: string
  email: string
  // The sidebar is a rail of icons: the button is one too, named by a tooltip beside it.
  rail: boolean
  // The theme the page shows, and choosing one: three choices, so radios, never a switch. The
  // marked row is a choice too: System is marked for an account that has chosen nothing, and
  // choosing it is what keeps it; and a choice whose save failed is sent again by choosing it.
  theme: ThemeChoice
  onTheme: (choice: ThemeChoice) => void
  // The background behind the pages, and choosing one, as the theme is: the default is marked
  // for an account that has chosen none.
  background: Background
  onBackground: (background: Background) => void
  // The account's own actions, last.
  actions: AccountAction[]
}

// Who is signed in, at the foot of the sidebar, and the menu it opens: everything the account can
// do that is not a page. The menu is portaled to <body>, as a Select's list is, so the sidebar's
// own box doesn't cut it.
export default function AccountMenu({
  organization,
  email,
  rail,
  theme,
  onTheme,
  background,
  onBackground,
  actions,
}: Props) {
  const menuId = useId()
  const triggerRef = useRef<HTMLButtonElement>(null)
  const menuRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)

  const dismiss = useCallback(() => setOpen(false), [])
  const close = useCallback(() => {
    setOpen(false)
    triggerRef.current?.focus()
  }, [])
  // Any choice closes the menu and hands focus back before it acts, in the item's own handler:
  // what it opens (a dialog) gives focus back to where it was. Never from a capture handler on
  // the menu: moving focus there rendered the menu away before the item's click reached it, so
  // in a browser no item did anything.
  const chose = (act: () => void) => {
    close()
    act()
  }
  const rows = THEME_CHOICES.length + 1 + BACKGROUND_CHOICES.length + 1 + actions.length + 2
  const style = useAnchoredList(open, triggerRef, menuRef, rows, dismiss, MENU_MAX_HEIGHT)
  useLeave(open, menuRef)

  const items = () => [
    ...(menuRef.current?.querySelectorAll<HTMLElement>('[role^="menuitem"]:not([aria-disabled="true"])') ??
      []),
  ]

  // Focus moves into the menu, to the first thing in it, as a menu button's does.
  useEffect(() => {
    if (open) items()[0]?.focus()
  }, [open])

  const onKeyDown = (e: KeyboardEvent) => {
    const all = items()
    const at = all.indexOf(document.activeElement as HTMLElement)
    const move = (to: number) => {
      e.preventDefault()
      all[(to + all.length) % all.length]?.focus()
    }
    switch (e.key) {
      case 'ArrowDown':
        move(at + 1)
        break
      case 'ArrowUp':
        move(at - 1)
        break
      case 'Home':
        move(0)
        break
      case 'End':
        move(all.length - 1)
        break
      case 'Escape':
        // Closes the menu only: reaching the document, it closed the drawer behind it too.
        e.preventDefault()
        e.stopPropagation()
        close()
        break
      case 'Tab':
        // The menu is outside the sidebar in the document: Tab goes back to its button, never on
        // from the end of <body>.
        e.preventDefault()
        e.stopPropagation()
        close()
        break
    }
  }

  const action = (a: AccountAction) => (
    <button key={a.label} type="button" role="menuitem" className="menu-item" onClick={() => chose(a.run)}>
      <svg viewBox="0 0 24 24" aria-hidden="true">
        <path d={a.d} />
      </svg>
      {a.label}
    </button>
  )

  const trigger = (
    <button
      ref={triggerRef}
      type="button"
      className={rail ? 'btn-icon' : 'account-trigger'}
      aria-label={rail ? 'Account' : undefined}
      aria-haspopup="menu"
      aria-expanded={open}
      aria-controls={open ? menuId : undefined}
      onClick={() => setOpen((o) => !o)}
    >
      {rail ? (
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d={ACCOUNT_ICON} />
        </svg>
      ) : (
        <>
          <span className="who">
            <span className="visually-hidden">Account: </span>
            {organization && <span className="tenant">{organization}</span>}
            <FullText text={email}>
              <span className="email">{email}</span>
            </FullText>
          </span>
          <svg className="account-chevron" viewBox="0 0 24 24" aria-hidden="true">
            <path d="M8 10l4-4 4 4M8 14l4 4 4-4" />
          </svg>
        </>
      )}
    </button>
  )

  return (
    <>
      {rail ? (
        <Tooltip text="Account" side="right" names>
          {trigger}
        </Tooltip>
      ) : (
        trigger
      )}
      {open &&
        createPortal(
          <div
            ref={menuRef}
            id={menuId}
            role="menu"
            aria-label="Account"
            className="select-list account-menu"
            style={style}
            onKeyDown={onKeyDown}
          >
            {rail && (
              <div className="account-menu-who">
                {organization && <span className="tenant">{organization}</span>}
                <span className="email">{email}</span>
              </div>
            )}
            <div role="group" aria-labelledby={`${menuId}-theme`} className="menu-group">
              <div id={`${menuId}-theme`} className="menu-heading">
                Theme
              </div>
              {THEME_CHOICES.map((t) => (
                <button
                  key={t.value}
                  type="button"
                  role="menuitemradio"
                  aria-checked={t.value === theme}
                  className="menu-item"
                  onClick={() => chose(() => onTheme(t.value))}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    {t.value === theme && <path d={CHECK_ICON} />}
                  </svg>
                  {t.label}
                </button>
              ))}
            </div>
            <div role="group" aria-labelledby={`${menuId}-background`} className="menu-group">
              <div id={`${menuId}-background`} className="menu-heading">
                Background
              </div>
              {BACKGROUND_CHOICES.map((b) => (
                <button
                  key={b.value}
                  type="button"
                  role="menuitemradio"
                  aria-checked={b.value === background}
                  className="menu-item"
                  onClick={() => chose(() => onBackground(b.value))}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true">
                    {b.value === background && <path d={CHECK_ICON} />}
                  </svg>
                  {b.label}
                </button>
              ))}
            </div>
            {actions.map(action)}
          </div>,
          document.body,
        )}
    </>
  )
}
