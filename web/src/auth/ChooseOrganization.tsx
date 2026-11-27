import { useState } from 'react'
import type { Organization } from '../api/client'
import { BrandLogo } from '../components/BrandMark'
import BusyLabel from '../components/BusyLabel'
import ErrorText from '../components/ErrorText'
import Waves from '../components/Waves'
import { errorMessage } from '../lib/errors'
import { useAuth } from './AuthContext'

// After signing in, for someone who belongs to more than one organization: which one to work
// in. Nothing of any of them is shown, or asked of the API, until one is chosen; the account
// menu switches between them afterwards.
export default function ChooseOrganization({ organizations }: { organizations: Organization[] }) {
  const { chooseOrganization, logout } = useAuth()
  const [entering, setEntering] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const act = (id: string, request: () => Promise<void>) => {
    setError(null)
    setEntering(id)
    request()
      .catch((e) => setError(errorMessage(e)))
      .finally(() => setEntering(null))
  }

  return (
    <div className="login">
      <Waves className="login-waves" />
      <div className="login-card">
        <div className="login-logo">
          <BrandLogo />
        </div>
        <h1 className="login-choose">Choose an organization</h1>
        <p className="login-tag">You belong to more than one. You can switch later from the account menu.</p>
        <ul className="login-organizations" aria-label="Your organizations">
          {organizations.map((o) => (
            <li key={o.id}>
              <button
                type="button"
                className="login-switch"
                disabled={entering !== null}
                onClick={() => act(o.id, () => chooseOrganization(o.id))}
              >
                <BusyLabel busy={entering === o.id} doing={`Opening ${o.name}…`}>
                  <span className="login-organization">{o.name}</span>
                </BusyLabel>
              </button>
            </li>
          ))}
        </ul>
        {error && <ErrorText>{error}</ErrorText>}
        <button
          type="button"
          className="login-out"
          disabled={entering !== null}
          onClick={() => act('', logout)}
        >
          Sign out
        </button>
      </div>
    </div>
  )
}
