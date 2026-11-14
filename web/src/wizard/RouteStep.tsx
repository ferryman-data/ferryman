import type { Connection, ConnectorCatalogEntry, ReadOptions, ReadSchema } from '../api/client'
import type { StreamFolders } from '../api/client'
import FolderPicker from '../components/FolderPicker'
import Select from '../components/Select'
import { listStatus } from '../lib/listState'
import { connectorName } from '../lib/connectors'
import ReadOptionFields from './ReadOptionFields'
import TargetFields from './TargetFields'

interface Props {
  sourceConns: Connection[]
  destConns: Connection[]
  // The connector catalog, for each connection's product name ("PostgreSQL").
  connectors: ConnectorCatalogEntry[]
  // Whether the connector catalog has loaded: what choosing a source asks of it (its tables, a
  // level above them first, or folders a level at a time) is the catalog's answer.
  catalogReady: boolean
  // The connections or the catalog are still being read; false once each answered or failed.
  connectionsLoading?: boolean
  sourceConnId: string
  destConnId: string
  // What the source calls the level above its tables ("Schema", "Database"); absent when it
  // has none. A connection that sets it up locks the selector to that value.
  namespaceLabel?: string
  namespace: string
  namespaceLocked: boolean
  namespaces: string[] | null
  // Asked for and not yet answered; false once the request failed.
  namespacesLoading?: boolean
  stream: string
  // null until the list for the chosen source (and namespace) has loaded.
  streams: string[] | null
  streamsError: string | null
  // Tables that already have a pipeline in this namespace, by name, with that pipeline's name.
  taken: Record<string, { id: string; name: string }>
  // For a source whose streams are folders (the catalog's `browsable_streams`): one level of
  // them. The folder is then typed or browsed to, and `streams` is never listed.
  loadFolders?: (under: string, search: string) => Promise<StreamFolders>
  onSelectSource: (id: string) => void
  onSelectNamespace: (n: string) => void
  onSelectStream: (s: string) => void
  // How the source reads the chosen stream (a folder's file format), for a source that takes
  // such settings: the settings shown and their values; null otherwise.
  readSchema?: ReadSchema | null
  readOptions?: ReadOptions | null
  onReadOption?: (key: string, value: string | boolean) => void
  onSelectDest: (id: string) => void
  // Where the pipeline writes, from what the destination declares; null for a destination that
  // declares nothing, which writes the source table's name in its own namespace.
  target: React.ComponentProps<typeof TargetFields> | null
}

// A connection the user may not use stays in the list, disabled with the reason, like a table
// that already has a pipeline: hiding it would leave them wondering where it went.
const connectionOption = (connectors: ConnectorCatalogEntry[]) => (c: Connection) => ({
  value: c.id,
  label: `${c.name} (${connectorName(connectors, c.connector)})`,
  ...(c.usable ? {} : { disabled: true, note: 'No access: restricted to other roles' }),
})

export default function RouteStep(p: Props) {
  // Tables are listed once there is a source and, for one with a level above its tables, a
  // choice of it. An empty answer says so: without it the step looked frozen.
  const listed = Boolean(p.sourceConnId) && (!p.namespaceLabel || Boolean(p.namespace))
  const streamsStatus = listed && !p.loadFolders ? listStatus(p.streams, p.streamsError) : null
  const where = p.namespaceLabel?.toLowerCase() ?? 'connection'
  return (
    <>
      <label>
        Source connection
        <Select
          value={p.sourceConnId}
          disabled={!p.catalogReady}
          loading={p.connectionsLoading ? 'Loading connections…' : undefined}
          placeholder="Select a connection…"
          options={p.sourceConns.map(connectionOption(p.connectors))}
          onChange={p.onSelectSource}
        />
      </label>
      {p.namespaceLabel && p.sourceConnId && (
        <label>
          {p.namespaceLabel}
          <Select
            value={p.namespace}
            disabled={p.namespaceLocked}
            // Only while there is nothing to show: a default already chosen stays readable.
            loading={
              p.namespacesLoading && !p.namespaceLocked && !p.namespace
                ? `Loading ${p.namespaceLabel.toLowerCase()}s…`
                : undefined
            }
            placeholder={`Select a ${p.namespaceLabel.toLowerCase()}…`}
            options={[...new Set([...(p.namespaces ?? []), p.namespace].filter(Boolean))].map((n) => ({
              value: n,
              label: n,
            }))}
            onChange={p.onSelectNamespace}
          />
        </label>
      )}
      {streamsStatus === 'loading' && (
        <label>
          Table / stream
          <Select value="" options={[]} loading="Loading tables…" onChange={p.onSelectStream} />
        </label>
      )}
      {streamsStatus === 'empty' && (
        <p className="muted">
          Nothing to read in this {where}.
          {p.namespaceLabel && !p.namespaceLocked && ` Choose another ${where}.`}
        </p>
      )}
      {listed && p.loadFolders && (
        <label>
          Folder
          <FolderPicker
            // What was typed belongs to this source and the level above its folders.
            key={`${p.sourceConnId}/${p.namespace}`}
            value={p.stream}
            placeholder="Type a path, or browse…"
            load={p.loadFolders}
            taken={p.taken}
            onChange={p.onSelectStream}
          />
        </label>
      )}
      {!p.loadFolders && p.streams && p.streams.length > 0 && (
        <label>
          Table / stream
          <Select
            value={p.stream}
            placeholder="Select a table…"
            options={p.streams.map((s) => {
              const pipeline = Object.hasOwn(p.taken, s) ? p.taken[s] : undefined
              return pipeline
                ? {
                    value: s,
                    label: s,
                    disabled: true,
                    note: `Pipeline already configured: ${pipeline.name}`,
                  }
                : { value: s, label: s }
            })}
            onChange={p.onSelectStream}
          />
        </label>
      )}
      {p.stream && p.readSchema && p.readOptions && p.onReadOption && (
        <ReadOptionFields schema={p.readSchema} values={p.readOptions} onChange={p.onReadOption} />
      )}
      {p.stream && (
        // The hint sits beside the label, not in it: inside, it was part of the select's name.
        <div className="field">
          <label>
            Destination connection
            <Select
              value={p.destConnId}
              disabled={!p.catalogReady}
              loading={p.connectionsLoading ? 'Loading connections…' : undefined}
              placeholder="Select a connection…"
              options={p.destConns.map(connectionOption(p.connectors))}
              onChange={p.onSelectDest}
            />
          </label>
          {!p.target && (
            <span className="muted small">
              Target table = source table ({p.stream}) in the destination schema.
            </span>
          )}
        </div>
      )}
      {p.stream && p.destConnId && p.target && <TargetFields {...p.target} />}
    </>
  )
}
