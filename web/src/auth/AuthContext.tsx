import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react'
import { api, ApiError, onUnauthorized, type User } from '../api/client'
import {
  applyBackground,
  followAccountBackground,
  forgetBackground,
  toAccountBackground,
  type AccountBackground,
  type Background,
} from '../background'
import { errorMessage } from '../lib/errors'
import { applyTheme, followAccount, toAccountTheme, type AccountTheme, type ThemeChoice } from '../theme'

interface AuthState {
  user: User | null
  loading: boolean
  // Why the sign-in page is showing when the visitor may have a session: a 401 mid-use, or a
  // server that couldn't answer /me. Null for a plain visitor or a deliberate sign-out.
  signedOutReason: string | null
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
  // Reads /me again, after a change it carries (the organization's name).
  reload: () => Promise<void>
  // After PUT /me/password, which ends every session, this one included.
  passwordChanged: () => void
  // Shows a theme at once and keeps it with the account; rejects when it was shown but not kept.
  chooseTheme: (choice: ThemeChoice) => Promise<void>
  // The same for the background behind the pages.
  chooseBackground: (background: Background) => Promise<void>
}

// What the account keeps of how the page looks.
type Preference = 'theme' | 'background'

const AuthCtx = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setAccount] = useState<User | null>(null)
  // Whose session this is, as of the last account read: a ref, so a queued save sees a sign-out
  // or another sign-in before it is sent.
  const who = useRef<string | null>(null)
  // Moves on with each choice made here, and again when its save answers: a read of the account
  // asked before either may carry an older one than the page shows. Counted for the theme and
  // the background apart, so a choice of one never makes a read of the other look stale.
  const choices = useRef<Record<Preference, number>>({ theme: 0, background: 0 })
  // The choices made here whose save has not answered: until it does, the account read from the
  // server is behind the page in that preference.
  const unsaved = useRef<Record<Preference, Set<symbol>>>({ theme: new Set(), background: new Set() })
  // Counts the account reads whose theme this page took.
  const adopted = useRef(0)
  // Saves of a theme or a background go one after another, so the account ends on the last one
  // chosen. One still waiting when its account has left (a sign-out, another sign-in) is never
  // sent: it would go with whoever's session the browser holds by then.
  const saves = useRef<Promise<unknown>>(Promise.resolve())
  const saveChoice = useCallback(
    (body: { theme?: AccountTheme; background?: AccountBackground; if_unset?: boolean }) => {
      const by = who.current
      // The account is named in the request too: another tab can sign the shared session in as
      // someone else without this page hearing of it, and the server then refuses the save.
      const save = saves.current.then(() =>
        who.current === by && by !== null ? api.updateMe({ ...body, account_id: by }) : null,
      )
      saves.current = save.catch(() => {})
      return save
    },
    [],
  )
  // Every account read from the server brings its theme (theme.ts:followAccount) and its
  // background (background.ts:followAccountBackground), unless a choice was made or saved here since the read was asked (`asked`, the count then) or one
  // is still being saved: the page is then ahead of what was read. An account that has chosen
  // no theme is offered this browser's choice, if it holds one; a failure is tried again at
  // the next read. Signed out, the page gives the background up (the sign-in page has its own).
  const setUser = useCallback(
    (next: User | null, asked: Record<Preference, number> = { ...choices.current }) => {
      if ((next?.id ?? null) !== who.current) unsaved.current = { theme: new Set(), background: new Set() }
      who.current = next?.id ?? null
      setAccount(next)
      if (next === null) {
        forgetBackground()
        return
      }
      const ahead = (of: Preference) => asked[of] !== choices.current[of] || unsaved.current[of].size > 0
      if (!ahead('background')) followAccountBackground(next.background)
      if (ahead('theme')) return
      adopted.current += 1
      const mine = followAccount(next.theme)
      if (mine === null) return
      // Offered, not set: another browser may have chosen for the account since this read, and
      // then the answer carries that choice, which this page takes as it would from any read.
      const by = next.id
      const offered = choices.current.theme
      const read = adopted.current
      saveChoice({ theme: mine, if_unset: true })
        .then((answer) => {
          if (answer === null || who.current !== by) return
          if (offered !== choices.current.theme || unsaved.current.theme.size > 0) return
          // A read of the account taken since the offer is newer than the offer's answer.
          if (read !== adopted.current) return
          followAccount(answer.theme)
        })
        .catch(() => {})
    },
    [saveChoice],
  )
  // Reads the account and takes the answer, knowing how many choices had been made when it asked.
  const read = useCallback(
    async (request: () => Promise<User>) => {
      const asked = { ...choices.current }
      setUser(await request(), asked)
    },
    [setUser],
  )
  const [loading, setLoading] = useState(true)
  const [signedOutReason, setSignedOutReason] = useState<string | null>(null)
  const signedIn = useRef(false)
  // A layout effect, not a passive one: it runs in the same commit that renders the user, so a
  // 401 arriving right after can't see a stale "not signed in" and drop the reason.
  useLayoutEffect(() => {
    signedIn.current = user !== null
  }, [user])

  useEffect(
    () =>
      onUnauthorized(() => {
        // Only someone who was signed in lost a session; an anonymous 401 is just "not yet".
        if (signedIn.current)
          setSignedOutReason('Your session ended — signed out elsewhere, or it expired. Sign in again.')
        setUser(null)
      }),
    [setUser],
  )

  useEffect(() => {
    read(api.me)
      .catch((e) => {
        setUser(null)
        // A 401 is just "not signed in"; anything else (server down, a 500) says nothing
        // about the session, and the plain sign-in page made it look like a sign-out.
        if (!(e instanceof ApiError && e.status === 401))
          setSignedOutReason(
            `Could not check your session (${errorMessage(e)}). Reload to try again, or sign in.`,
          )
      })
      .finally(() => setLoading(false))
  }, [read, setUser])

  const login = async (email: string, password: string) => {
    await read(() => api.login(email, password))
    setSignedOutReason(null)
  }
  const logout = async () => {
    await api.logout()
    setUser(null)
  }
  const reload = async () => {
    await read(api.me)
  }
  const passwordChanged = () => {
    // Before the render: a poll answered 401 meanwhile must not replace this reason.
    signedIn.current = false
    setSignedOutReason('Your password was changed. Sign in with the new one.')
    setUser(null)
  }

  // A choice already shown is kept with the account. Until its save answers, the account read
  // from the server is behind the page.
  const keep = async (of: Preference, body: { theme: AccountTheme } | { background: AccountBackground }) => {
    choices.current[of] += 1
    const mine = Symbol()
    const waiting = unsaved.current[of]
    waiting.add(mine)
    try {
      await saveChoice(body)
    } finally {
      waiting.delete(mine)
      // A read asked while the save was out may have been answered from before it. Only while
      // the account is still the one that chose: counted after it left, the save's end made
      // the next account's own sign-in look stale, and its theme was never shown.
      if (unsaved.current[of] === waiting) choices.current[of] += 1
    }
  }
  const chooseTheme = (choice: ThemeChoice) => {
    applyTheme(choice)
    return keep('theme', { theme: toAccountTheme(choice) })
  }
  const chooseBackground = (background: Background) => {
    applyBackground(background)
    return keep('background', { background: toAccountBackground(background) })
  }

  return (
    <AuthCtx.Provider
      value={{
        user,
        loading,
        signedOutReason,
        login,
        logout,
        reload,
        passwordChanged,
        chooseTheme,
        chooseBackground,
      }}
    >
      {children}
    </AuthCtx.Provider>
  )
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthCtx)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
