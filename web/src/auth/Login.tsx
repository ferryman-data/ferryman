import { useState, type CSSProperties, type FormEvent } from 'react'
import { useAuth } from './AuthContext'

// One shared rotation speed, staggered 3s apart, so the zones trail each other through the
// same hue sequence. Positions stay inside the lattice's own radial mask — a zone outside
// it has no hexagons to recolour.
const HEX_ZONES: Record<string, string>[] = [
  { '--x': '33%', '--y': '38%', '--s': '580px', '--d': '60s', '--o': '0s' },
  { '--x': '68%', '--y': '40%', '--s': '540px', '--d': '60s', '--o': '-3s' },
  { '--x': '50%', '--y': '74%', '--s': '560px', '--d': '60s', '--o': '-6s' },
]

export default function Login() {
  const { login } = useAuth()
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
      {HEX_ZONES.map((z, i) => (
        <span key={i} className="hex-zone" style={z as CSSProperties} aria-hidden />
      ))}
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
          <span className="word">DataRoute</span>
        </div>
        <p className="login-tag">Move data between systems, on a schedule you trust.</p>
        <input
          type="email"
          placeholder="Email"
          value={email}
          onChange={(e) => setEmail(e.target.value)}
          autoFocus
        />
        <input
          type="password"
          placeholder="Password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
        {error && <p className="error">{error}</p>}
        <button type="submit" disabled={busy}>
          {busy ? 'Signing in…' : 'Sign in'}
        </button>
      </form>
    </div>
  )
}
