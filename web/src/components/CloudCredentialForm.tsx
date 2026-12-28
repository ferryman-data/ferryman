import { useEffect, useState } from 'react'
import { api, type AccessTeam, type CloudCredential, type CloudProvider } from '../api/client'
import { useCan } from '../auth/permissions'
import { PROVIDER_NAMES } from '../lib/cloud'
import { loadFailed } from '../lib/errors'
import FieldHelp from './FieldHelp'
import { useToast } from '../toast/ToastContext'
import { NO_TEAMS } from '../lib/teams'
import ErrorText from './ErrorText'
import BusyLabel from './BusyLabel'

interface Field {
  key: string
  label: string
  hint: string
  placeholder?: string
  optional?: boolean
}

// The non-secret fields per cloud, in form order, and the secret's own label.
const FIELDS: Record<CloudProvider, { fields: Field[]; secret: string; identity: string[] }> = {
  azure: {
    fields: [
      {
        key: 'directory_id',
        label: 'Directory (tenant) ID',
        hint: 'The Microsoft Entra directory the app is registered in; its ID or domain.',
        placeholder: '00000000-0000-0000-0000-000000000000',
      },
      {
        key: 'client_id',
        label: 'Application (client) ID',
        hint: "The app registration's ID, on its Overview page.",
        placeholder: '00000000-0000-0000-0000-000000000000',
      },
    ],
    secret: 'Client secret',
    identity: ['directory_id', 'client_id'],
  },
  aws: {
    fields: [
      {
        key: 'access_key_id',
        label: 'Access key ID',
        hint: "An IAM user's access key.",
        placeholder: 'AKIAIOSFODNN7EXAMPLE',
      },
      { key: 'region', label: 'Region', hint: 'Where its databases are.', placeholder: 'eu-west-1' },
      {
        key: 'role_arn',
        label: 'Role to assume',
        hint: 'Optional. Sign in as this IAM role, with the key only able to assume it.',
        placeholder: 'arn:aws:iam::123456789012:role/ferryman',
        optional: true,
      },
    ],
    secret: 'Secret access key',
    identity: ['access_key_id'],
  },
}

interface Props {
  existing?: CloudCredential
  onDone: () => void
}

export default function CloudCredentialForm({ existing, onDone }: Props) {
  const can = useCan()
  const toast = useToast()
  const editing = existing != null
  const editable = editing ? can('cloud_credentials:update') : can('cloud_credentials:create')
  const [provider, setProvider] = useState<CloudProvider>(existing?.provider ?? 'azure')
  const [name, setName] = useState(existing?.name ?? '')
  const [settings, setSettings] = useState<Record<string, string>>(existing?.settings ?? {})
  const [secret, setSecret] = useState('')
  // A new credential is for admins only until teams are ticked.
  const [restricted, setRestricted] = useState(existing ? existing.access_teams != null : true)
  const [accessTeams, setAccessTeams] = useState<string[]>(existing?.access_teams ?? [])
  const [teamOptions, setTeamOptions] = useState<AccessTeam[] | null>(null)
  const [teamOptionsError, setTeamOptionsError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .cloudCredentialAccessTeams()
      .then(setTeamOptions)
      .catch((e) => setTeamOptionsError(loadFailed('the roles', e)))
  }, [])

  const spec = FIELDS[provider]
  const value = (key: string) => settings[key] ?? ''
  // The server keeps the stored secret only for the same client or access key id: a secret is
  // that id's own.
  const identityChanged =
    editing && spec.identity.some((k) => value(k).trim() !== (existing.settings[k] ?? ''))
  const needsSecret = !editing || identityChanged
  // The first field still to fill, in form order, so a disabled button says why.
  const blocker = (): string | null => {
    if (name.trim() === '') return 'Give the credential a name.'
    const empty = spec.fields.find((f) => !f.optional && value(f.key).trim() === '')
    if (empty) return `Enter the ${empty.label}.`
    return needsSecret && secret === '' ? `Enter the ${spec.secret}.` : null
  }
  const why = blocker()
  // As ConnectionForm marks its own: inside the label, outside its accessible name.
  const requiredMark = <span aria-hidden="true"> *</span>

  const save = async () => {
    setBusy(true)
    setError(null)
    const own = Object.fromEntries(spec.fields.map((f) => [f.key, value(f.key).trim()]))
    const access_teams = restricted ? accessTeams : null
    try {
      if (editing) {
        await api.updateCloudCredential(existing.id, {
          name: name.trim(),
          settings: own,
          access_teams,
          ...(secret ? { secret } : {}),
        })
        toast.success(`${name.trim()} saved`)
      } else {
        await api.createCloudCredential({ name: name.trim(), provider, settings: own, secret, access_teams })
        toast.success(`${name.trim()} added`)
      }
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the credential')
      setBusy(false)
    }
  }

  return (
    <form
      className="card form form-page"
      noValidate
      onSubmit={(e) => {
        e.preventDefault()
        if (editable && !why && !busy) void save()
      }}
    >
      {error && <ErrorText>{error}</ErrorText>}
      {!editable && <p className="muted small">You can see this credential but not change it.</p>}
      {editing ? (
        <div className="field">
          <span className="field-name">Cloud</span>
          <span>{PROVIDER_NAMES[provider]}</span>
        </div>
      ) : (
        <fieldset className="enum-field">
          <legend>
            <span className="field-name">Cloud</span>
          </legend>
          <div className="choice-grid">
            {(['azure', 'aws'] as const).map((p) => (
              <label key={p} className={provider === p ? 'option-card on' : 'option-card'}>
                <input
                  type="radio"
                  name="cc-provider"
                  checked={provider === p}
                  onChange={() => {
                    setProvider(p)
                    setSettings({})
                    // One cloud's secret is never the other's, and the box shows only dots.
                    setSecret('')
                  }}
                />
                <span>
                  <span className="t">{PROVIDER_NAMES[p]}</span>
                  <span className="d">
                    {p === 'azure'
                      ? 'A Microsoft Entra service principal: an app registration and its client secret.'
                      : 'An IAM access key, optionally limited to assuming one role.'}
                  </span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
      )}
      <label>
        <span>Name{requiredMark}</span>
        <input
          value={name}
          maxLength={100}
          disabled={!editable}
          required
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      <div className="form-section">Sign-in</div>
      {spec.fields.map((f) => (
        <div key={f.key} className="field">
          <span className="field-name">
            <label htmlFor={`cc-${f.key}`} className="field-label">
              {f.label}
              {!f.optional && requiredMark}
            </label>
          </span>
          <input
            id={`cc-${f.key}`}
            aria-describedby={`cc-${f.key}-help`}
            className="mono"
            value={value(f.key)}
            placeholder={f.placeholder}
            disabled={!editable}
            required={!f.optional}
            spellCheck={false}
            onChange={(e) => setSettings((s) => ({ ...s, [f.key]: e.target.value }))}
          />
          <FieldHelp id={`cc-${f.key}-help`} text={f.hint} />
        </div>
      ))}
      <div className="field">
        <span className="field-name">
          <label htmlFor="cc-secret" className="field-label">
            {spec.secret}
            {needsSecret && requiredMark}
          </label>
        </span>
        <input
          id="cc-secret"
          aria-describedby="cc-secret-help"
          type="password"
          value={secret}
          autoComplete="new-password"
          placeholder={editing && !identityChanged ? '•••••••• unchanged' : undefined}
          disabled={!editable}
          required={needsSecret}
          onChange={(e) => setSecret(e.target.value)}
        />
        <FieldHelp id="cc-secret-help" text="Stored encrypted. It is never shown again." />
        {identityChanged && (
          <span className="muted small">
            Re-enter the {spec.secret.toLowerCase()}: it belongs to the ID you changed.
          </span>
        )}
      </div>
      <div className="form-section">Access</div>
      <fieldset className="enum-field">
        <legend>
          <span className="field-name">Who can give a connection this credential</span>
        </legend>
        <label className={restricted ? 'option-card on' : 'option-card'}>
          <input
            type="radio"
            name="cc-access"
            checked={restricted}
            disabled={!editable}
            onChange={() => setRestricted(true)}
          />
          <span>
            <span className="t">Admins and the teams ticked</span>
            <span className="d">Everyone else can still use connections that already have it.</span>
          </span>
        </label>
        {/* Under the choice they belong to, and so the cards are stacked, not side by side as on the
            connection form: after both, the teams read as part of "Everyone who can create
            connections". */}
        {restricted && (
          <div className="access-teams" role="group" aria-label="Teams that can use it">
            {teamOptionsError && <ErrorText>{teamOptionsError}</ErrorText>}
            {teamOptions?.map((option) => (
              <label key={option.key} className="perm">
                <input
                  type="checkbox"
                  checked={accessTeams.includes(option.key)}
                  disabled={!editable}
                  onChange={(e) =>
                    setAccessTeams((current) =>
                      e.target.checked ? [...current, option.key] : current.filter((k) => k !== option.key),
                    )
                  }
                />
                {option.name}
              </label>
            ))}
            {teamOptions && accessTeams.length === 0 && (
              <span className="muted small">
                With none ticked, only admins can use it.{teamOptions.length === 0 && ` ${NO_TEAMS}`}
              </span>
            )}
          </div>
        )}
        <label className={!restricted ? 'option-card on' : 'option-card'}>
          <input
            type="radio"
            name="cc-access"
            checked={!restricted}
            disabled={!editable}
            onChange={() => setRestricted(false)}
          />
          <span>
            <span className="t">Everyone who can create connections</span>
            <span className="d">
              Anyone who can create a connection can point it at whatever this credential can sign in to.
            </span>
          </span>
        </label>
      </fieldset>
      <div className="actions">
        {editable && (
          <button type="submit" disabled={busy || Boolean(why)} aria-describedby={why ? 'cc-why' : undefined}>
            <BusyLabel busy={busy} doing="Saving…">
              {editing ? 'Save changes' : 'Add credential'}
            </BusyLabel>
          </button>
        )}
        <button type="button" className="link" onClick={onDone}>
          {editable ? 'Cancel' : 'Back to organization'}
        </button>
      </div>
      {editable && why && (
        <p id="cc-why" className="muted small wizard-why">
          {why}
        </p>
      )}
    </form>
  )
}
