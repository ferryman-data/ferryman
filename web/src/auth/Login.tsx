import { useState, type CSSProperties, type FormEvent } from 'react'
import BrandMark from '../components/BrandMark'
import { useAuth } from './AuthContext'

// All three start on the accent and walk the same hue sequence, but at slightly different
// speeds, so they separate on their own rather than being offset into place. The rates are
// deliberately close (1 : 1.12 : 1.35) — no zone should read as the fast one — and the
// whole palette turns over in well under half a minute. The durations are primes, so the
// arrangement does not repeat for two hours. Positions stay inside the lattice's own
// radial mask — a zone outside it has no hexagons to recolor.
const HEX_ZONES: Record<string, string>[] = [
  { '--x': '34%', '--y': '36%', '--s': '880px', '--d': '17s', '--o': '0s' },
  { '--x': '66%', '--y': '38%', '--s': '880px', '--d': '19s', '--o': '0s' },
  { '--x': '50%', '--y': '76%', '--s': '880px', '--d': '23s', '--o': '0s' },
]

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
      <div className="hex-zones" aria-hidden>
        {HEX_ZONES.map((z, i) => (
          <span key={i} className="hex-zone" style={z as CSSProperties} />
        ))}
      </div>
      <form className="login-card" onSubmit={submit}>
        <div className="login-mark">
          <BrandMark size={48} className="glyph" />
          <h1 className="word">Ferryman</h1>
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
