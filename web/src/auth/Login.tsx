import { useState, type CSSProperties, type FormEvent } from 'react'
import { useAuth } from './AuthContext'

// Coprime durations, so the five zones never realign and the composition does not repeat.
// Negative delays start each one at a different point in the hue rotation. Positions stay
// inside the lattice's own radial mask — a zone outside it has no hexagons to recolour.
const HEX_ZONES: Record<string, string>[] = [
  { '--x': '50%', '--y': '48%', '--s': '640px', '--d': '47s', '--o': '0s' },
  { '--x': '30%', '--y': '32%', '--s': '460px', '--d': '61s', '--o': '-13s' },
  { '--x': '70%', '--y': '30%', '--s': '420px', '--d': '73s', '--o': '-29s' },
  { '--x': '27%', '--y': '68%', '--s': '440px', '--d': '89s', '--o': '-41s' },
  { '--x': '73%', '--y': '70%', '--s': '480px', '--d': '103s', '--o': '-7s' },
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
