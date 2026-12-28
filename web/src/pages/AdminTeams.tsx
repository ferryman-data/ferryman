import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Team } from '../api/client'
import { useCan } from '../auth/permissions'
import { loadFailed } from '../lib/errors'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import { SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import { PlusIcon } from '../components/ActionIcons'
import TableScroll from '../components/TableScroll'

export default function AdminTeams() {
  const can = useCan()
  const navigate = useNavigate()
  const [teams, setTeams] = useState<Team[] | null>(null)
  const [error, setError] = useState<string | null>(null)

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listTeams()
      .then((t) => {
        if (!isCurrent()) return
        setTeams(t)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('teams', e))
      })
  }, [beginRequest])
  useEffect(() => {
    void load()
  }, [load])

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Teams</h1>
          <span className="subtitle">
            Groups of users. A connection or cloud credential can be restricted to teams; a role says what
            their members may do with it.
          </span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="teams" onRefresh={load} />
          </div>
          <div className="list-actions">
            {can('teams:create') && (
              <Link to="/admin/teams/new" className="btn">
                <PlusIcon />
                New team
              </Link>
            )}
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th>Name</th>
                <th className="grow">Description</th>
                <th className="num">Members</th>
              </tr>
            </thead>
            <tbody>
              {(teams ?? []).map((t) => (
                <tr
                  key={t.id}
                  className="clickable"
                  onClick={(e) => {
                    // A click on the name link navigates by itself; the row must not push it again.
                    if (!(e.target as HTMLElement).closest('a')) navigate(`/admin/teams/${t.id}`)
                  }}
                >
                  <td>
                    <Link to={`/admin/teams/${t.id}`} className="link">
                      {t.name}
                    </Link>
                  </td>
                  <td className="grow muted card-full" data-label="Description">
                    {t.description}
                  </td>
                  <td className="num" data-label="Members">
                    {t.members.length}
                  </td>
                </tr>
              ))}
              {listStatus(teams, error) === 'loading' && <SkeletonRows />}
              {teams && teams.length === 0 && (
                <EmptyRow colSpan={3} title="No teams yet">
                  Until there is one, a restricted connection is for admins only.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot shown={teams?.length ?? 0} total={teams?.length ?? null} noun={['team', 'teams']} />
      </div>
    </div>
  )
}
