import { useEffect, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { api, type Team, type UserRow } from '../api/client'
import { useCan } from '../auth/permissions'
import Breadcrumb from '../components/Breadcrumb'
import FormSkeleton from '../components/FormSkeleton'
import PageState from '../components/PageState'
import TeamForm from '../components/TeamForm'
import { loadFailed } from '../lib/errors'

// Keyed on the id, so moving between teams never shows the previous one's fields.
export default function TeamEdit() {
  const { id } = useParams<{ id: string }>()
  return <TeamEditPage key={id} id={id} />
}

function TeamEditPage({ id }: { id: string | undefined }) {
  const navigate = useNavigate()
  const can = useCan()
  // Changing a team needs the users to tick (teams:update implies users:view); reading it doesn't.
  const listsUsers = can('teams:update')
  const [users, setUsers] = useState<UserRow[] | null>(null)
  const [team, setTeam] = useState<Team | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!id) return
    if (listsUsers)
      api
        .listUsers()
        .then(setUsers)
        .catch((e) => setError(loadFailed('the users', e)))
    api
      .getTeam(id)
      .then(setTeam)
      .catch((e) => setError(loadFailed('this team', e)))
  }, [id, listsUsers])

  if (error || !team || (listsUsers && !users))
    return (
      <PageState
        section={{ label: 'Teams', to: '/admin/teams' }}
        error={error}
        loading={
          <FormSkeleton
            className="card form roles-editor"
            fields={2}
            fieldsClass="role-fields"
            groups={1}
            label="Loading the team…"
          />
        }
      />
    )

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <Breadcrumb trail={[{ label: 'Teams', to: '/admin/teams' }, { label: team.name }]} />
        </div>
      </div>
      <TeamForm users={users} existing={team} onDone={() => navigate('/admin/teams')} />
    </div>
  )
}
