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
import {
  api,
  ApiError,
  onOrganizationChanged,
  onUnauthorized,
  showsOrganization,
  type Account,
  type Organization,
  type User,
} from '../api/client'
import { errorMessage } from '../lib/errors'
import { applyTheme, followAccount, toAccountTheme, type AccountTheme, type ThemeChoice } from '../theme'

interface AuthState {
  // Whoever is signed in and in an organization: null while signed out, and while someone in
  // several organizations has yet to choose one (`choosing`).
  user: User | null
  // The organizations to choose from, for someone signed in who is in none yet; else null.
  choosing: Organization[] | null
  // Enters one of the user's organizations: the first choice after signing in, or a switch.
  chooseOrganization: (id: string) => Promise<void>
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
}

const AuthCtx = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [account, setAccount] = useState<Account | null>(null)
  // Whose session this is, as of the last account read: a ref, so a queued save sees a sign-out
  // or another sign-in before it is sent.
  const who = useRef<string | null>(null)
  // Moves on with each theme choice made here, and again when its save answers. A read of the
  // account asked before either may carry an older theme than the page shows.
  const choices = useRef(0)
  // The choices made here whose save has not answered: until it does, the account read from the
  // server is behind the page.
  const unsaved = useRef(new Set<symbol>())
  // Counts the account reads whose theme this page took.
  const adopted = useRef(0)
  // Saves of the theme go one after another, so the account ends on the last one chosen. One
  // still waiting when its account has left (a sign-out, another sign-in) is never sent: it
  // would go with whoever's session the browser holds by then.
  const themeSaves = useRef<Promise<unknown>>(Promise.resolve())
  const saveTheme = useCallback((body: { theme: AccountTheme; if_unset?: boolean }) => {
    const by = who.current
    // The account is named in the request too: another tab can sign the shared session in as
    // someone else without this page hearing of it, and the server then refuses the save.
    const save = themeSaves.current.then(() =>
      who.current === by && by !== null ? api.updateMe({ ...body, account_id: by }) : null,
    )
    themeSaves.current = save.catch(() => {})
    return save
  }, [])
  // Every account read from the server brings its theme (theme.ts:followAccount), unless a
  // choice was made or saved here since the read was asked (`asked`, the count then) or one
  // is still being saved: the page is then ahead of what was read. An account that has chosen
  // none is offered this browser's choice, if it holds one; a failure is tried again at the
  // next read.
  const setUser = useCallback(
    (next: Account | null, asked: number = choices.current) => {
      if ((next?.id ?? null) !== who.current) unsaved.current = new Set()
      who.current = next?.id ?? null
      setAccount(next)
      if (next === null) return
      if (asked !== choices.current || unsaved.current.size > 0) return
      adopted.current += 1
      const mine = followAccount(next.theme)
      if (mine === null) return
      // Offered, not set: another browser may have chosen for the account since this read, and
      // then the answer carries that choice, which this page takes as it would from any read.
      const by = next.id
      const offered = choices.current
      const read = adopted.current
      saveTheme({ theme: mine, if_unset: true })
        .then((answer) => {
          if (answer === null || who.current !== by) return
          if (offered !== choices.current || unsaved.current.size > 0) return
          // A read of the account taken since the offer is newer than the offer's answer.
          if (read !== adopted.current) return
          followAccount(answer.theme)
        })
        .catch(() => {})
    },
    [saveTheme],
  )
  // Reads the account and takes the answer, knowing how many choices had been made when it asked.
  const read = useCallback(
    async (request: () => Promise<Account>) => {
      const asked = choices.current
      setUser(await request(), asked)
    },
    [setUser],
  )
  // An account is a user once its session is in an organization.
  const user = account !== null && account.tenant_id !== null ? (account as User) : null
  const choosing = account !== null && user === null ? account.organizations : null
  const [loading, setLoading] = useState(true)
  const [signedOutReason, setSignedOutReason] = useState<string | null>(null)
  const signedIn = useRef(false)
  // A layout effect, not a passive one: it runs in the same commit that renders the user, so a
  // 401 arriving right after can't see a stale "not signed in" and drop the reason.
  useLayoutEffect(() => {
    signedIn.current = account !== null
    // In the same commit that renders the organization, so no request of its pages goes without.
    showsOrganization(account?.tenant_id ?? null)
  }, [account])

  // The session is in another organization than this page shows (another tab switched): follow
  // the session. App keys the shell by the organization, so every page starts again in it.
  useEffect(
    () =>
      onOrganizationChanged(() => {
        read(api.me).catch(() => {})
      }),
    [read],
  )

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
  const chooseOrganization = async (id: string) => {
    await read(() => api.chooseOrganization(id))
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

  const chooseTheme = async (choice: ThemeChoice) => {
    applyTheme(choice)
    choices.current += 1
    const mine = Symbol()
    const waiting = unsaved.current
    waiting.add(mine)
    try {
      await saveTheme({ theme: toAccountTheme(choice) })
    } finally {
      waiting.delete(mine)
      // A read asked while the save was out may have been answered from before it. Only while
      // the account is still the one that chose: counted after it left, the save's end made
      // the next account's own sign-in look stale, and its theme was never shown.
      if (unsaved.current === waiting) choices.current += 1
    }
  }

  return (
    <AuthCtx.Provider
      value={{
        user,
        choosing,
        chooseOrganization,
        loading,
        signedOutReason,
        login,
        logout,
        reload,
        passwordChanged,
        chooseTheme,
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
