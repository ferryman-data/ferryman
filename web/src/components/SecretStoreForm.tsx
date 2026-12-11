import { useEffect, useState } from 'react'
import { api, type AccessTeam, type ConnectionCredential, type SecretStore } from '../api/client'
import { useCan } from '../auth/permissions'
import { loadFailed } from '../lib/errors'
import { STORE_TYPE_NAMES, namesTyped } from '../lib/secretStores'
import { NO_TEAMS } from '../lib/teams'
import { useToast } from '../toast/ToastContext'
import BusyLabel from './BusyLabel'
import ErrorText from './ErrorText'
import FieldHelp from './FieldHelp'
import Select from './Select'

interface Props {
  existing?: SecretStore
  onDone: () => void
}

// One form for a new secret store and an existing one, built as the cloud credential's is. It
// holds no secret: a store is where secrets are, how to sign in to it, and which it gives out.
export default function SecretStoreForm({ existing, onDone }: Props) {
  const can = useCan()
  const toast = useToast()
  const editing = existing != null
  const editable = editing ? can('secret_stores:update') : can('secret_stores:create')
  const type = existing?.type ?? 'azure_key_vault'
  const [name, setName] = useState(existing?.name ?? '')
  const [vault, setVault] = useState(existing?.settings.vault ?? '')
  const [signIn, setSignIn] = useState<SecretStore['sign_in']>(existing?.sign_in ?? 'host')
  const [clientId, setClientId] = useState(existing?.settings.client_id ?? '')
  const [credentialId, setCredentialId] = useState(existing?.cloud_credential?.id ?? '')
  const [credentials, setCredentials] = useState<ConnectionCredential[] | null>(null)
  const [credentialsError, setCredentialsError] = useState<string | null>(null)
  const [names, setNames] = useState((existing?.allowed_names ?? []).join('\n'))
  // A new store is for admins only until teams are ticked.
  const [restricted, setRestricted] = useState(existing ? existing.access_teams != null : true)
  const [accessTeams, setAccessTeams] = useState<string[]>(existing?.access_teams ?? [])
  const [teamOptions, setTeamOptions] = useState<AccessTeam[] | null>(null)
  const [teamOptionsError, setTeamOptionsError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .secretStoreAccessTeams()
      .then(setTeamOptions)
      .catch((e) => setTeamOptionsError(loadFailed('the teams', e)))
    api
      .secretStoreCloudCredentials()
      .then(setCredentials)
      .catch((e) => setCredentialsError(loadFailed('the cloud credentials', e)))
  }, [])

  // The store's own credential stays listed though the user may not give it out: keeping it is
  // allowed.
  const credentialOptions = [
    ...(credentials ?? []),
    ...(existing?.cloud_credential && !credentials?.some((c) => c.id === existing.cloud_credential!.id)
      ? [existing.cloud_credential]
      : []),
  ]
  const allowed = namesTyped(names)
  // The first thing still to fill, in form order, so a disabled button says why.
  const why =
    name.trim() === ''
      ? 'Give the secret store a name.'
      : vault.trim() === ''
        ? "Enter the key vault's name."
        : signIn === 'credential' && !credentialId
          ? 'Choose a cloud credential.'
          : null
  const requiredMark = <span aria-hidden="true"> *</span>

  const save = async () => {
    setBusy(true)
    setError(null)
    const body = {
      name: name.trim(),
      settings: {
        vault: vault.trim(),
        ...(signIn === 'host' && clientId.trim() ? { client_id: clientId.trim() } : {}),
      },
      sign_in: signIn,
      cloud_credential_id: signIn === 'credential' ? credentialId : null,
      allowed_names: allowed,
      access_teams: restricted ? accessTeams : null,
    }
    try {
      if (editing) {
        await api.updateSecretStore(existing.id, body)
        toast.success(`${body.name} saved`)
      } else {
        await api.createSecretStore({ ...body, type })
        toast.success(`${body.name} added`)
      }
      onDone()
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not save the secret store')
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
      {!editable && <p className="muted small">You can see this secret store but not change it.</p>}
      <div className="field wide">
        <span className="field-name">Type</span>
        <span>{STORE_TYPE_NAMES[type]}</span>
      </div>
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
      <div className="field">
        <span className="field-name">
          <label htmlFor="ss-vault" className="field-label">
            Key vault name{requiredMark}
          </label>
        </span>
        <input
          id="ss-vault"
          aria-describedby="ss-vault-help"
          className="mono"
          value={vault}
          placeholder="prod-vault"
          maxLength={24}
          disabled={!editable}
          required
          spellCheck={false}
          autoCapitalize="off"
          onChange={(e) => setVault(e.target.value)}
        />
        <FieldHelp id="ss-vault-help" text="The first part of its address: <name>.vault.azure.net." />
      </div>
      <div className="form-section">Sign-in</div>
      <fieldset className="enum-field">
        <legend>
          <span className="field-name">Sign in to the vault with</span>
        </legend>
        <label className={signIn === 'host' ? 'option-card on' : 'option-card'}>
          <input
            type="radio"
            name="ss-sign-in"
            checked={signIn === 'host'}
            disabled={!editable}
            onChange={() => setSignIn('host')}
          />
          <span>
            <span className="t">The host&apos;s own identity</span>
            <span className="d">
              The managed or workload identity of the machines Ferryman runs on, the API and the workers
              alike. Nothing secret is stored.
            </span>
          </span>
        </label>
        {signIn === 'host' && (
          <div className="field under-card">
            <span className="field-name">
              <label htmlFor="ss-client-id" className="field-label">
                Identity&apos;s client ID
              </label>
            </span>
            <input
              id="ss-client-id"
              aria-describedby="ss-client-id-help"
              className="mono"
              value={clientId}
              placeholder="00000000-0000-0000-0000-000000000000"
              disabled={!editable}
              spellCheck={false}
              onChange={(e) => setClientId(e.target.value)}
            />
            <FieldHelp
              id="ss-client-id-help"
              text="Optional. Only for a host with more than one identity: the one to sign in as."
            />
          </div>
        )}
        <label className={signIn === 'credential' ? 'option-card on' : 'option-card'}>
          <input
            type="radio"
            name="ss-sign-in"
            checked={signIn === 'credential'}
            disabled={!editable}
            onChange={() => setSignIn('credential')}
          />
          <span>
            <span className="t">A cloud credential</span>
            <span className="d">
              One of the organization&apos;s Azure credentials: a service principal and its client secret.
            </span>
          </span>
        </label>
        {signIn === 'credential' && (
          <div className="field under-card">
            <span className="field-name">
              <label htmlFor="ss-credential" className="field-label">
                Cloud credential{requiredMark}
              </label>
            </span>
            {credentialsError && <ErrorText>{credentialsError}</ErrorText>}
            <Select
              id="ss-credential"
              describedBy="ss-credential-help"
              required
              disabled={!editable}
              loading={credentials === null && !credentialsError ? 'Loading cloud credentials…' : undefined}
              placeholder="Choose a cloud credential"
              value={credentialId}
              options={credentialOptions.map((c) => ({ value: c.id, label: c.name }))}
              onChange={setCredentialId}
            />
            <FieldHelp
              id="ss-credential-help"
              text={
                credentials !== null && credentialOptions.length === 0
                  ? 'There is no Azure cloud credential you can use. Add one under Cloud credentials first.'
                  : 'It needs permission to read secrets in the vault.'
              }
            />
          </div>
        )}
      </fieldset>
      <div className="form-section">Secrets</div>
      <div className="field wide">
        <span className="field-name">
          <label htmlFor="ss-names" className="field-label">
            Secrets it gives out
          </label>
        </span>
        <textarea
          id="ss-names"
          aria-describedby="ss-names-help"
          className="key-text"
          rows={4}
          value={names}
          placeholder={'warehouse-password\nsource-*'}
          disabled={!editable}
          spellCheck={false}
          autoCapitalize="off"
          onChange={(e) => setNames(e.target.value)}
        />
        <FieldHelp
          id="ss-names-help"
          text="One a line: a secret's name, or the start of a name ending in *. A connection can read only these, whatever else the sign-in can read."
        />
        {allowed.length === 0 && (
          <span className="muted small">With none listed, no connection can read a secret from it.</span>
        )}
      </div>
      <div className="form-section">Access</div>
      <fieldset className="enum-field">
        <legend>
          <span className="field-name">Who can have a connection read its secrets</span>
        </legend>
        <label className={restricted ? 'option-card on' : 'option-card'}>
          <input
            type="radio"
            name="ss-access"
            checked={restricted}
            disabled={!editable}
            onChange={() => setRestricted(true)}
          />
          <span>
            <span className="t">Admins and the teams ticked</span>
            <span className="d">Everyone else can still use connections that already read from it.</span>
          </span>
        </label>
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
            name="ss-access"
            checked={!restricted}
            disabled={!editable}
            onChange={() => setRestricted(false)}
          />
          <span>
            <span className="t">Everyone who can edit connections</span>
            <span className="d">
              Anyone who can create or edit a connection can have it read any secret this store gives out.
            </span>
          </span>
        </label>
      </fieldset>
      {editing && existing.connections.length > 0 && (
        <p className="muted small">Read by: {existing.connections.join(', ')}.</p>
      )}
      <div className="actions">
        {editable && (
          <button type="submit" disabled={busy || Boolean(why)} aria-describedby={why ? 'ss-why' : undefined}>
            <BusyLabel busy={busy} doing="Saving…">
              {editing ? 'Save changes' : 'Add secret store'}
            </BusyLabel>
          </button>
        )}
        <button type="button" className="link" onClick={onDone}>
          {editable ? 'Cancel' : 'Back to organization'}
        </button>
      </div>
      {editable && why && (
        <p id="ss-why" className="muted small wizard-why">
          {why}
        </p>
      )}
    </form>
  )
}
