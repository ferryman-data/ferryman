import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type AccessTeam, type CloudCredential } from '../api/client'
import { useAuth } from '../auth/AuthContext'
import { useCan } from '../auth/permissions'
import ConfirmDialog from '../components/ConfirmDialog'
import DeleteButton from '../components/DeleteButton'
import { SpinnerIcon, TestIcon } from '../components/TestIcons'
import Tooltip, { FullText } from '../components/Tooltip'
import { PROVIDER_NAMES, accessText, credentialIdentity } from '../lib/cloud'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { listStatus } from '../lib/listState'
import { useToast } from '../toast/ToastContext'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import { SkeletonRows } from '../components/Skeleton'
import BusyLabel from '../components/BusyLabel'
import { PlusIcon } from '../components/ActionIcons'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'

// The organization the session is in: every user, connection, pipeline and key here belongs to
// it. Its settings are its name, shown in the sidebar, and its cloud credentials, which
// connections can sign in with. Each part shows to whoever may use it.
export default function Organization() {
  const can = useCan()
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Organization</h1>
          <span className="subtitle">
            The organization you are working in. Its name shows in the sidebar, and where its members choose
            between their organizations.
          </span>
        </div>
      </div>
      {can('organization:update') && <OrganizationName />}
      {can('cloud_credentials:view') && <CloudCredentials />}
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
      await reload()
      setNameEdit(null)
      toast.success(`Organization renamed to ${out.name}`)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Could not rename the organization')
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <h2 className="label">Organization name</h2>
      <form
        className="card form"
        noValidate
        onSubmit={(e) => {
          e.preventDefault()
          if (!busy && name.trim() && !unchanged) void save()
        }}
      >
        {error && <ErrorText>{error}</ErrorText>}
        <label>
          Name<span aria-hidden="true"> *</span>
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

  const load = useCallback(() => {
    return api
      .listCloudCredentials()
      .then((c) => {
        setCredentials(c)
        setErrorFor('credentials', null)
      })
      .catch((e) => setErrorFor('credentials', loadFailed('the cloud credentials', e)))
  }, [setErrorFor])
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
      <h2 className="label">Cloud credentials</h2>
      <p className="muted small">
        Sign-ins to Azure and AWS that connections can use instead of a database password. Their secrets are
        stored encrypted and never shown again.
      </p>
      {errors.credentials && <ErrorText>{errors.credentials}</ErrorText>}
      {errors.teams && <ErrorText>{errors.teams}</ErrorText>}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-actions">
            <RefreshButton what="cloud credentials" onRefresh={load} />
            {can('cloud_credentials:create') && (
              <Link to="/admin/organization/cloud-credentials/new" className="btn">
                <PlusIcon />
                New cloud credential
              </Link>
            )}
          </div>
        </div>
        <div className="table-scroll">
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
        </div>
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
