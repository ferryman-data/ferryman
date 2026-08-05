import type { Connection } from '../api/client'
import ColumnTable from '../components/ColumnTable'
import Select from '../components/Select'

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
        <Select
          value={p.sourceConnId}
          placeholder="Select a connection…"
          options={p.sourceConns.map((c) => ({
            value: c.id,
            label: `${c.name} (${c.connector})`,
          }))}
          onChange={p.onSelectSource}
        />
      </label>
      {p.streams.length > 0 && (
        <label>
          Table / stream
          <Select
            value={p.stream}
            placeholder="Select a table…"
            options={p.streams.map((s) => ({ value: s, label: s }))}
            onChange={p.onSelectStream}
          />
        </label>
      )}
      <ColumnTable columns={p.columns} />
      {p.stream && (
        <label>
          Destination connection
          <Select
            value={p.destConnId}
            placeholder="Select a connection…"
            options={p.destConns.map((c) => ({
              value: c.id,
              label: `${c.name} (${c.connector})`,
            }))}
            onChange={p.onSelectDest}
          />
          <span className="muted small">
            Target table = source table ({p.stream}) in the destination schema.
          </span>
        </label>
      )}
    </>
  )
}
