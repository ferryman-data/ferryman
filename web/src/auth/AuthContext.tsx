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
  // Saves of the theme go one after another, so the account ends on the last one chosen.
  const themeSaves = useRef<Promise<unknown>>(Promise.resolve())
  const saveTheme = useCallback((theme: AccountTheme) => {
    const save = themeSaves.current.then(() => api.updateMe({ theme }))
    themeSaves.current = save.catch(() => {})
    return save
  }, [])
  // Every account read from the server brings its theme (theme.ts:followAccount). One that has
  // chosen none is given this browser's choice, if it holds one; a failure is tried again at
  // the next read.
  const setUser = useCallback(
    (next: Account | null) => {
      setAccount(next)
      if (next === null) return
      const mine = followAccount(next.theme)
      if (mine !== null) saveTheme(mine).catch(() => {})
    },
    [saveTheme],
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
        api
          .me()
          .then(setUser)
          .catch(() => {})
      }),
    [setUser],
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
    api
      .me()
      .then(setUser)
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
  }, [setUser])

  const login = async (email: string, password: string) => {
    setUser(await api.login(email, password))
    setSignedOutReason(null)
  }
  const logout = async () => {
    await api.logout()
    setUser(null)
  }
  const chooseOrganization = async (id: string) => {
    setUser(await api.chooseOrganization(id))
  }
  const reload = async () => {
    setUser(await api.me())
  }
  const passwordChanged = () => {
    // Before the render: a poll answered 401 meanwhile must not replace this reason.
    signedIn.current = false
    setSignedOutReason('Your password was changed. Sign in with the new one.')
    setUser(null)
  }

  const chooseTheme = async (choice: ThemeChoice) => {
    applyTheme(choice)
    await saveTheme(toAccountTheme(choice))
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
