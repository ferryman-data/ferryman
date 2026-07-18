import type { Connection } from '../api/client'
import ColumnTable from '../components/ColumnTable'

interface Props {
  sourceConns: Connection[]
  destConns: Connection[]
  sourceConnId: string
  destConnId: string
  stream: string
  streams: string[]
  columns: Record<string, string>
  onSelectSource: (id: string) => void
  onSelectStream: (s: string) => void
  onSelectDest: (id: string) => void
}

export default function RouteStep(p: Props) {
  return (
    <>
      <label>
        Source connection
        <select value={p.sourceConnId} onChange={(e) => p.onSelectSource(e.target.value)}>
          <option value="">Select a connection…</option>
          {p.sourceConns.map((c) => (
            <option key={c.id} value={c.id}>
              {c.name} ({c.connector})
            </option>
          ))}
        </select>
      </label>
      {p.streams.length > 0 && (
        <label>
          Table / stream
          <select value={p.stream} onChange={(e) => p.onSelectStream(e.target.value)}>
            <option value="">Select a table…</option>
            {p.streams.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
      )}
      <ColumnTable columns={p.columns} />
      {p.stream && (
        <label>
          Destination connection
          <select value={p.destConnId} onChange={(e) => p.onSelectDest(e.target.value)}>
            <option value="">Select a connection…</option>
            {p.destConns.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name} ({c.connector})
              </option>
            ))}
          </select>
          <span className="muted small">
            Target table = source table ({p.stream}) in the destination schema.
          </span>
        </label>
      )}
    </>
  )
}
