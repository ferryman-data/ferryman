import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Pipeline } from '../api/client'
import { pipelineStatusClass, statusLabel } from '../lib/runs'
import PipelineActions from '../components/PipelineActions'
import Wizard from '../wizard/Wizard'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'

export default function Pipelines() {
  const navigate = useNavigate()
  const [pipelines, setPipelines] = useState<Pipeline[] | null>(null)
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = () => {
    api.listPipelines().then(setPipelines).catch((e) => setError(loadFailed('pipelines', e)))
  }
  useEffect(load, [])

  if (creating) {
    return (
      <div>
        <div className="page-head">
          <h2>New pipeline</h2>
        </div>
        <Wizard
          onDone={() => {
            setCreating(false)
            load()
          }}
          onCancel={() => setCreating(false)}
        />
      </div>
    )
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Pipelines</h2>
          <span className="subtitle">Configured data routes from source to destination.</span>
        </div>
        <button onClick={() => setCreating(true)}>+ New pipeline</button>
      </div>
      {error && <p className="error">{error}</p>}
      <table className="grid">
        <thead>
          <tr>
            <th>Name</th>
            <th>Stream</th>
            <th>Read</th>
            <th>Write</th>
            <th>Schedule</th>
            <th>Status</th>
            <th className="actions-cell" />
          </tr>
        </thead>
        <tbody>
          {(pipelines ?? []).map((p) => (
            <tr
              key={p.id}
              className="clickable"
              onClick={() => navigate(`/pipelines/${p.id}`)}
            >
              <td>
                <Link to={`/pipelines/${p.id}`} className="link">
                  {p.name}
                </Link>
              </td>
              <td className="mono">{p.stream}</td>
              <td><span className="tag">{p.read_strategy}</span></td>
              <td><span className="tag">{p.write_mode}</span></td>
              <td><span className="tag">{p.schedule_type}</span></td>
              <td><span className={pipelineStatusClass(p.status)}>{statusLabel(p.status)}</span></td>
              <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                <PipelineActions pipeline={p} onChanged={load} />
              </td>
            </tr>
          ))}
          {listStatus(pipelines, error) === 'loading' && (
            <tr>
              <td colSpan={7} className="muted">
                Loading…
              </td>
            </tr>
          )}
          {listStatus(pipelines, error) === 'empty' && (
            <tr>
              <td colSpan={7} className="empty">
                <span className="empty-t">No pipelines yet</span>
                Create one to start routing data.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
