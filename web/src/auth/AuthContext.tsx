import { createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { api, onUnauthorized, type User } from '../api/client'

interface AuthState {
  user: User | null
  loading: boolean
  // Why a signed-in user was dropped (a 401 mid-use); null after a deliberate sign-out.
  signedOutReason: string | null
  login: (email: string, password: string) => Promise<void>
  logout: () => Promise<void>
}

const AuthCtx = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(null)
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
    [],
  )

  useEffect(() => {
    api
      .me()
      .then(setUser)
      .catch(() => setUser(null))
      .finally(() => setLoading(false))
  }, [])

  const login = async (email: string, password: string) => {
    setUser(await api.login(email, password))
    setSignedOutReason(null)
  }
  const logout = async () => {
    await api.logout()
    setUser(null)
  }

  return (
    <AuthCtx.Provider value={{ user, loading, signedOutReason, login, logout }}>{children}</AuthCtx.Provider>
  )
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthCtx)
  if (!ctx) throw new Error('useAuth must be used within AuthProvider')
  return ctx
}
