import Notice from '../components/Notice'
import { useEffect, useState, type FormEvent } from 'react'
import { api, ssoStartUrl, type SignInMethods } from '../api/client'
import { BrandLogo } from '../components/BrandMark'
import { useAuth } from './AuthContext'
import LoginArt from './LoginArt'
import ErrorText from '../components/ErrorText'
import FieldHelp from '../components/FieldHelp'
import { SSO_ERROR_PARAM, ssoErrorText, withoutSsoError } from '../lib/sso'

// Until the API says otherwise the page is what it was before single sign-on: a password form.
const PASSWORD_ONLY: SignInMethods = { password: 'all', sso: null }
// Said once to assistive tech, in the card; from 1024px it is the headline beside it (LoginArt).
const TAGLINE = 'Ferry data between systems, on a schedule you trust.'

export default function Login() {
  const { login, signedOutReason } = useAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  // A single sign-on that signed nobody in comes back here with a code in the address.
  const [error, setError] = useState<string | null>(() => {
    const code = new URLSearchParams(window.location.search).get(SSO_ERROR_PARAM)
    return code === null ? null : ssoErrorText(code)
  })
  const [busy, setBusy] = useState(false)
  const [methods, setMethods] = useState(PASSWORD_ONLY)
  // With passwords kept for a few accounts, the form shows only to someone who asks for it.
  const [passwordAsked, setPasswordAsked] = useState(false)
  const here = withoutSsoError(window.location.pathname, window.location.search)

  useEffect(() => {
    // A failure leaves the password form: the session check has already said the API is down.
    api.signInMethods().then(setMethods, () => {})
  }, [])

  useEffect(() => {
    // The code is said once: a reload, or a bookmark of this address, doesn't say it again.
    if (here !== window.location.pathname + window.location.search)
      window.history.replaceState(window.history.state, '', here)
  }, [here])

  const limited = methods.sso !== null && methods.password === 'limited'
  const showPassword = !limited || passwordAsked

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
      <div className="login-slab">
        <LoginArt tagline={TAGLINE} />
        <form className="login-card" noValidate onSubmit={submit}>
          <h1 className="login-logo">
            <BrandLogo />
            <span className="visually-hidden">Ferryman</span>
          </h1>
          <p className="login-tag">{TAGLINE}</p>
          {signedOutReason && <Notice tone="warn" role="status" title={signedOutReason} />}
          {methods.sso !== null && limited && (
            <a className={showPassword ? 'btn-secondary' : 'btn'} href={ssoStartUrl(here)}>
              Sign in with {methods.sso}
            </a>
          )}
          {limited && !showPassword && (
            <>
              {error && <ErrorText>{error}</ErrorText>}
              <button type="button" className="login-switch" onClick={() => setPasswordAsked(true)}>
                Sign in with a password
              </button>
            </>
          )}
          {showPassword && (
            <PasswordFields
              email={email}
              password={password}
              setEmail={setEmail}
              setPassword={setPassword}
              limitedTo={limited ? methods.sso : null}
            />
          )}
          {showPassword && error && <ErrorText>{error}</ErrorText>}
          {showPassword && (
            <button type="submit" disabled={busy}>
              {busy ? 'Signing in…' : 'Sign in'}
            </button>
          )}
          {methods.sso !== null && !limited && (
            <>
              <p className="login-or">or</p>
              <a className="btn-secondary" href={ssoStartUrl(here)}>
                Sign in with {methods.sso}
              </a>
            </>
          )}
        </form>
      </div>
    </div>
  )
}

function PasswordFields({
  email,
  password,
  setEmail,
  setPassword,
  limitedTo,
}: {
  email: string
  password: string
  setEmail: (value: string) => void
  setPassword: (value: string) => void
  // The provider's name when passwords are kept for a few accounts only, else null.
  limitedTo: string | null
}) {
  return (
    <>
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
          aria-describedby={limitedTo === null ? undefined : 'login-password-help'}
        />
      </label>
      {limitedTo !== null && (
        <FieldHelp
          id="login-password-help"
          text={`A password works only for the accounts kept for when ${limitedTo} is unavailable.`}
        />
      )}
    </>
  )
}
