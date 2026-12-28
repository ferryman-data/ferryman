import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type AccessTeam, type CloudCredential, type SecretStore } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import { SpinnerIcon, TestIcon } from '../components/TestIcons'
import Tooltip, { FullText } from '../components/Tooltip'
import { PROVIDER_NAMES, accessText, credentialIdentity } from '../lib/cloud'
import { givenOut, storeAccessText, storeSignIn } from '../lib/secretStores'
import FieldHelp from '../components/FieldHelp'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { useToast } from '../toast/ToastContext'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import { SkeletonRows } from '../components/Skeleton'
import BusyLabel from '../components/BusyLabel'
import { PlusIcon } from '../components/ActionIcons'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import TableScroll from '../components/TableScroll'

// The organization the session is in: every user, connection, pipeline and key here belongs to
// it. Its settings are its name, shown in the sidebar, its cloud credentials, which connections
// can sign in with, and its secret stores, which connections can read a secret from. Each part
// shows to whoever may use it.
export default function Organization() {
  const can = useCan()
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Organization</h1>
          <span className="subtitle">
            Everyone who signs in here works in this one organization. Its name shows in the sidebar.
          </span>
        </div>
      </div>
      {can('organization:update') && <OrganizationName />}
      {can('cloud_credentials:view') && <CloudCredentials />}
      {can('secret_stores:view') && <SecretStores />}
    </div>
  )
}

function OrganizationName() {
  const { user, reload } = useAuth()
  const toast = useToast()
  const current = user?.tenant_name ?? ''
  const [nameEdit, setNameEdit] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const name = nameEdit ?? current
  const unchanged = name.trim() === current
  const why = !name.trim() ? 'Enter a name.' : unchanged ? 'Change the name to save it.' : null

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const out = await api.renameOrganization(name.trim())
      toast.success(`Organization renamed to ${out.name}`)
      // The name is saved by now: a read that fails is not a rename that did.
      try {
        await reload()
        setNameEdit(null)
      } catch {
        toast.error('Could not read the new name back. Reload the page to see it.')
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not rename the organization')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <form
        className="card form"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          if (!busy && name.trim() && !unchanged) void save()
        }}
      >
        <h2 className="card-title">Organization name</h2>
        {error && <ErrorText>{error}</ErrorText>}
        <label>
          <span>
            Name<span aria-hidden="true"> *</span>
          </span>
          <input value={name} maxLength={255} required onChange={(e) => setNameEdit(e.target.value)} />
        </label>
        <div className="actions">
          <button
            type="submit"
            disabled={busy || Boolean(why)}
            aria-describedby={why ? 'organization-name-why' : undefined}
          >
            <BusyLabel busy={busy} doing="Saving…">
              Save name
            </BusyLabel>
          </button>
        </div>
        {why && (
          <p id="organization-name-why" className="muted small wizard-why">
            {why}
          </p>
        )}
      </form>
    </>
  )
}

function CloudCredentials() {
  const navigate = useNavigate()
  const can = useCan()
  const toast = useToast()
  const [credentials, setCredentials] = useState<CloudCredential[] | null>(null)
  const [teams, setTeams] = useState<AccessTeam[]>([])
  const [, setErrorFor, errors] = useErrorSlots()
  // Only in-flight ids: the outcome is reported as a toast, as a connection test's is.
  const [testing, setTesting] = useState<Set<string>>(new Set())
  const [pendingDelete, setPendingDelete] = useState<CloudCredential | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listCloudCredentials()
      .then((c) => {
        if (!isCurrent()) return
        setCredentials(c)
        setErrorFor('credentials', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('credentials', loadFailed('the cloud credentials', e))
      })
  }, [beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])
  useEffect(() => {
    // Names for the access column; without them it shows team ids, which still says who.
    api
      .cloudCredentialAccessTeams()
      .then(setTeams)
      .catch((e) => setErrorFor('teams', loadFailed('the team names', e)))
  }, [setErrorFor])
  const teamNames = Object.fromEntries(teams.map((t) => [t.key, t.name]))

  const runTest = async (c: CloudCredential) => {
    setTesting((t) => new Set(t).add(c.id))
    try {
      const result = await api.testCloudCredential(c.id)
      if (result.ok) toast.success(`${c.name}: signed in as ${result.identity}`)
      else toast.error(`${c.name}: ${result.error}`)
    } catch (e) {
      toast.error(`${c.name}: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setTesting((t) => {
        const next = new Set(t)
        next.delete(c.id)
        return next
      })
    }
  }

  const remove = async (c: CloudCredential) => {
    setDeleting(true)
    try {
      setDeleteError(null)
      await api.deleteCloudCredential(c.id)
      toast.success(`${c.name}: deleted`)
      setPendingDelete(null)
      load()
    } catch (e) {
      // Kept in the dialog: a credential a connection uses is refused (409), naming them.
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setDeleting(false)
    }
  }

  const status = listStatus(credentials, errors.credentials ?? null)
  return (
    <>
      {errors.credentials && <ErrorText>{errors.credentials}</ErrorText>}
      {errors.teams && <ErrorText>{errors.teams}</ErrorText>}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <h2 className="card-title">Cloud credentials</h2>
            <RefreshButton what="cloud credentials" onRefresh={load} />
          </div>
          <div className="list-actions">
            {can('cloud_credentials:create') && (
              <Link to="/admin/organization/cloud-credentials/new" className="btn">
                <PlusIcon />
                New cloud credential
              </Link>
            )}
          </div>
        </div>
        <p className="list-help">
          Sign-ins to Azure and AWS that connections can use instead of a database password. Their secrets are
          stored encrypted and never shown again.
        </p>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Name</th>
                <th>Cloud</th>
                <th>Signs in as</th>
                <th>Who can use it</th>
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {(credentials ?? []).map((c) => {
                const isTesting = testing.has(c.id)
                return (
                  <tr
                    key={c.id}
                    className="clickable"
                    onClick={(e) => {
                      // A click on the name link navigates by itself; the row must not push it again.
                      if (!(e.target as HTMLElement).closest('a'))
                        navigate(`/admin/organization/cloud-credentials/${c.id}`)
                    }}
                  >
                    <FullText text={c.name}>
                      <td className="grow">
                        <Link to={`/admin/organization/cloud-credentials/${c.id}`} className="link">
                          {c.name}
                        </Link>
                      </td>
                    </FullText>
                    <td data-label="Cloud">{PROVIDER_NAMES[c.provider]}</td>
                    <td className="mono" data-label="Signs in as">
                      <FullText text={credentialIdentity(c)}>
                        <span className="cap">{credentialIdentity(c)}</span>
                      </FullText>
                    </td>
                    <td data-label="Who can use it">{accessText(c.access_teams, teamNames)}</td>
                    <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                      <div className="row-actions">
                        {can('cloud_credentials:update') && (
                          <Tooltip text={isTesting ? 'Signing in…' : 'Test sign-in'}>
                            <button
                              className={isTesting ? 'btn-icon act-test busy' : 'btn-icon act-test'}
                              disabled={isTesting}
                              aria-busy={isTesting}
                              aria-label={`Test ${c.name}`}
                              onClick={() => void runTest(c)}
                            >
                              {isTesting ? <SpinnerIcon /> : <TestIcon />}
                            </button>
                          </Tooltip>
                        )}
                        {can('cloud_credentials:delete') && (
                          <DeleteButton
                            label={`Delete ${c.name}`}
                            title="Delete cloud credential"
                            onClick={() => {
                              setDeleteError(null)
                              setPendingDelete(c)
                            }}
                          />
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
              {status === 'loading' && <SkeletonRows />}
              {status === 'empty' && (
                <EmptyRow colSpan={5} title="No cloud credentials">
                  Add an Azure service principal or an AWS access key for connections to sign in with.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot
          shown={credentials?.length ?? 0}
          total={credentials?.length ?? null}
          noun={['cloud credential', 'cloud credentials']}
        />
      </div>
      {pendingDelete && (
        <ConfirmDialog
          title="Delete cloud credential"
          body={
            <>
              <strong>{pendingDelete.name}</strong> and its stored secret will be removed. Nothing in the
              cloud changes: revoke the secret there too if it is no longer needed.
            </>
          }
          busy={deleting}
          error={deleteError}
          onConfirm={() => void remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </>
  )
}

function SecretStores() {
  const navigate = useNavigate()
  const can = useCan()
  const toast = useToast()
  const [stores, setStores] = useState<SecretStore[] | null>(null)
  const [teams, setTeams] = useState<AccessTeam[]>([])
  const [, setErrorFor, errors] = useErrorSlots()
  // The store whose test is being asked for, the secret to read as proof, and how it went.
  const [testOf, setTestOf] = useState<SecretStore | null>(null)
  const [testSecret, setTestSecret] = useState('')
  const [testing, setTesting] = useState(false)
  const [testError, setTestError] = useState<string | null>(null)
  const [pendingDelete, setPendingDelete] = useState<SecretStore | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listSecretStores()
      .then((s) => {
        if (!isCurrent()) return
        setStores(s)
        setErrorFor('stores', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('stores', loadFailed('the secret stores', e))
      })
  }, [beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])
  useEffect(() => {
    // Names for the access column; without them it shows team ids, which still says who.
    api
      .secretStoreAccessTeams()
      .then(setTeams)
      .catch((e) => setErrorFor('teams', loadFailed('the team names', e)))
  }, [setErrorFor])
  const teamNames = Object.fromEntries(teams.map((t) => [t.key, t.name]))

  const runTest = async (s: SecretStore) => {
    setTesting(true)
    setTestError(null)
    try {
      const result = await api.testSecretStore(s.id, testSecret.trim() || undefined)
      if (result.ok) {
        toast.success(result.read ? `${s.name}: signed in and read ${result.read}` : `${s.name}: signed in`)
        setTestOf(null)
      } else setTestError(result.error)
    } catch (e) {
      setTestError(e instanceof Error ? e.message : String(e))
    } finally {
      setTesting(false)
    }
  }

  const remove = async (s: SecretStore) => {
    setDeleting(true)
    try {
      setDeleteError(null)
      await api.deleteSecretStore(s.id)
      toast.success(`${s.name}: deleted`)
      setPendingDelete(null)
      load()
    } catch (e) {
      // Kept in the dialog: a store a connection reads from is refused (409), naming them.
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setDeleting(false)
    }
  }

  const status = listStatus(stores, errors.stores ?? null)
  return (
    <>
      {errors.stores && <ErrorText>{errors.stores}</ErrorText>}
      {errors.teams && <ErrorText>{errors.teams}</ErrorText>}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <h2 className="card-title">Secret stores</h2>
            <RefreshButton what="secret stores" onRefresh={load} />
          </div>
          <div className="list-actions">
            {can('secret_stores:create') && (
              <Link to="/admin/organization/secret-stores/new" className="btn">
                <PlusIcon />
                New secret store
              </Link>
            )}
          </div>
        </div>
        <p className="list-help">
          Key vaults that connections can read a password from, by its name, each time they connect. Ferryman
          never writes to a store and never keeps what it reads.
        </p>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Name</th>
                <th>Vault</th>
                <th>Signs in with</th>
                <th>Gives out</th>
                <th>Who can use it</th>
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {(stores ?? []).map((s) => (
                <tr
                  key={s.id}
                  className="clickable"
                  onClick={(e) => {
                    // A click on the name link navigates by itself; the row must not push it again.
                    if (!(e.target as HTMLElement).closest('a'))
                      navigate(`/admin/organization/secret-stores/${s.id}`)
                  }}
                >
                  <FullText text={s.name}>
                    <td className="grow">
                      <Link to={`/admin/organization/secret-stores/${s.id}`} className="link">
                        {s.name}
                      </Link>
                    </td>
                  </FullText>
                  <td className="mono" data-label="Vault">
                    <FullText text={s.settings.vault}>
                      <span className="cap">{s.settings.vault}</span>
                    </FullText>
                  </td>
                  <td data-label="Signs in with">
                    <FullText text={storeSignIn(s)}>
                      <span className="cap">{storeSignIn(s)}</span>
                    </FullText>
                  </td>
                  <td data-label="Gives out">
                    <FullText text={givenOut(s.allowed_names)}>
                      <span className="cap">{givenOut(s.allowed_names)}</span>
                    </FullText>
                  </td>
                  <td data-label="Who can use it">{storeAccessText(s.access_teams, teamNames)}</td>
                  <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                    <div className="row-actions">
                      {can('secret_stores:update') && (
                        <Tooltip text="Test sign-in">
                          <button
                            className="btn-icon act-test"
                            aria-label={`Test ${s.name}`}
                            onClick={() => {
                              setTestError(null)
                              setTestSecret('')
                              setTestOf(s)
                            }}
                          >
                            <TestIcon />
                          </button>
                        </Tooltip>
                      )}
                      {can('secret_stores:delete') && (
                        <DeleteButton
                          label={`Delete ${s.name}`}
                          title="Delete secret store"
                          onClick={() => {
                            setDeleteError(null)
                            setPendingDelete(s)
                          }}
                        />
                      )}
                    </div>
                  </td>
                </tr>
              ))}
              {status === 'loading' && <SkeletonRows />}
              {status === 'empty' && (
                <EmptyRow colSpan={6} title="No secret stores">
                  Add an Azure Key Vault for connections to read their passwords from.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot
          shown={stores?.length ?? 0}
          total={stores?.length ?? null}
          noun={['secret store', 'secret stores']}
        />
      </div>
      {testOf && (
        <ConfirmDialog
          title={`Test ${testOf.name}`}
          body="Signs in to the vault from the API now. Name a secret to read it as proof: its value is never shown."
          confirmLabel="Test sign-in"
          danger={false}
          asForm
          busy={testing}
          error={testError}
          onConfirm={() => void runTest(testOf)}
          onCancel={() => setTestOf(null)}
        >
          <label className="modal-typed">
            <span>Secret to read</span>
            <input
              className="mono"
              aria-describedby="ss-test-help"
              value={testSecret}
              maxLength={127}
              spellCheck={false}
              autoCapitalize="off"
              onChange={(e) => setTestSecret(e.target.value)}
            />
          </label>
          <FieldHelp id="ss-test-help" text="Optional. One of the names the store gives out." />
        </ConfirmDialog>
      )}
      {pendingDelete && (
        <ConfirmDialog
          title="Delete secret store"
          body={
            <>
              <strong>{pendingDelete.name}</strong> will be removed. Nothing in the vault changes.
            </>
          }
          busy={deleting}
          error={deleteError}
          onConfirm={() => void remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </>
  )
}
