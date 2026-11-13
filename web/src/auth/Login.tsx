import { useState, type FormEvent } from 'react'
import { BrandLogo } from '../components/BrandMark'
import { useAuth } from './AuthContext'
import ErrorText from '../components/ErrorText'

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
      <svg className="login-waves" viewBox="0 0 1440 320" preserveAspectRatio="none" aria-hidden="true">
        <path
          className="wave-1"
          d="M0,120 C240,60 480,180 720,120 C960,60 1200,180 1440,110 L1440,320 L0,320 Z"
        />
        <path
          className="wave-2"
          d="M0,180 C200,130 420,230 720,185 C1020,140 1240,235 1440,180 L1440,320 L0,320 Z"
        />
        <path
          className="wave-3"
          d="M0,245 C260,200 500,290 760,250 C1020,210 1220,290 1440,240 L1440,320 L0,320 Z"
        />
        <path className="crest" d="M0,245 C260,200 500,290 760,250 C1020,210 1220,290 1440,240" />
      </svg>
      <form className="login-card" onSubmit={submit}>
        <h1 className="login-logo">
          <BrandLogo />
          <span className="visually-hidden">Ferryman</span>
        </h1>
        <p className="login-tag">Ferry data between systems, on a schedule you trust.</p>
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
        {error && <ErrorText>{error}</ErrorText>}
        <button type="submit" disabled={busy}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  )
}
