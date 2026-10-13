import { useState, type FormEvent } from 'react'
import { useAuth } from './AuthContext'

export default function Login() {
  const { login, signedOutReason } = useAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setError(null)
    setBusy(true)
    try {
      await login(email, password)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Login failed')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="login">
      <form className="login-card" onSubmit={submit}>
        <div className="login-mark">
          <svg className="glyph" viewBox="0 0 48 48" fill="none" aria-hidden>
            <path
              d="M11 24H21M21 24L33 13M21 24L33 35"
              stroke="var(--accent)"
              strokeWidth="3.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            />
            <circle cx="11" cy="24" r="4.5" fill="var(--bg)" stroke="var(--accent)" strokeWidth="3" />
            <circle cx="34" cy="12" r="4" fill="var(--accent)" />
            <circle cx="34" cy="36" r="4" fill="var(--accent)" />
          </svg>
          <h1 className="word">DataRoute</h1>
        </div>
        <p className="login-tag">Move data between systems, on a schedule you trust.</p>
        {signedOutReason && (
          <p className="login-notice" role="status">
            {signedOutReason}
          </p>
        )}
        <label className="login-field">
          Email
          <input
            type="email"
            autoComplete="username"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            autoFocus
          />
        </label>
        <label className="login-field">
          Password
          <input
            type="password"
            autoComplete="current-password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
          />
        </label>
        {error && <p className="error">{error}</p>}
        <button type="submit" disabled={busy}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  )
}
