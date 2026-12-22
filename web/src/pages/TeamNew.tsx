import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, type UserRow } from '../api/client'
import Breadcrumb from '../components/Breadcrumb'
import TeamForm from '../components/TeamForm'
import { loadFailed } from '../lib/errors'
import ErrorText from '../components/ErrorText'
import FormSkeleton from '../components/FormSkeleton'

export default function TeamNew() {
  const navigate = useNavigate()
  const [users, setUsers] = useState<UserRow[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    api
      .listUsers()
      .then(setUsers)
      .catch((e) => setError(loadFailed('the users', e)))
  }, [])

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Teams', to: '/admin/teams' }, { label: 'New team' }]} />
        </div>
      </div>
      {/* Not before the users: the form showed nobody to tick, and stayed so under an error. */}
      {error ? (
        <ErrorText>{error}</ErrorText>
      ) : users ? (
        <TeamForm users={users} onDone={() => navigate('/admin/teams')} />
      ) : (
        <FormSkeleton
          className="card form roles-editor"
          fields={2}
          fieldsClass="role-fields"
          groups={1}
          label="Loading the users…"
        />
      )}
    </div>
  )
}
