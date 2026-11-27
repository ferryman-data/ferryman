// A connector's icon: the kind of system it connects to, the same for every product of that kind,
// drawn in the app's own line style rather than a vendor's logo (Microsoft's icon terms allow
// Azure's product icons only in diagrams, training and documentation). Keyed by the connector's
// name (`Connection.connector`, the catalog's `name`); one the SPA doesn't know gets a plug.
// Decorative: the name or connector is always beside it.
const KINDS: Record<string, 'database' | 'storage' | 'documents'> = {
  postgres: 'database',
  azuresql: 'database',
  mysql: 'database',
  snowflake: 'database',
  azureblob: 'storage',
  s3: 'storage',
  azurecosmos: 'documents',
}

const GLYPHS = {
  // A relational database.
  database: (
    <>
      <ellipse cx="12" cy="5.5" rx="7" ry="2.5" />
      <path d="M5 5.5v13c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5v-13" />
      <path d="M5 12c0 1.4 3.1 2.5 7 2.5s7-1.1 7-2.5" />
    </>
  ),
  // Files in storage: a container of them.
  storage: (
    <>
      <path d="M3.5 9.5h17v9a1.5 1.5 0 0 1-1.5 1.5H5a1.5 1.5 0 0 1-1.5-1.5Z" />
      <path d="M6.5 9.5V4.5h6l2.5 2.5v2.5" />
      <path d="M12.5 4.5V7H15" />
      <path d="M9.5 14h5" />
    </>
  ),
  // A document database: JSON's braces.
  documents: (
    <>
      <path d="M9 4.5c-1.9 0-2.75.85-2.75 2.5v2.5c0 1.25-.6 1.95-1.75 2.5 1.15.55 1.75 1.25 1.75 2.5v2.5c0 1.65.85 2.5 2.75 2.5" />
      <path d="M15 4.5c1.9 0 2.75.85 2.75 2.5v2.5c0 1.25.6 1.95 1.75 2.5-1.15.55-1.75 1.25-1.75 2.5v2.5c0 1.65-.85 2.5-2.75 2.5" />
    </>
  ),
  plug: (
    <>
      <path d="M9 3v4M15 3v4" />
      <path d="M7 7h10v4a5 5 0 0 1-10 0Z" />
      <path d="M12 16v5" />
    </>
  ),
}

// A file format's label, in the band across a page icon: four letters at most read at
// --icon-lg; five only just. Formats a pipeline reads as files, not a Delta table, which is a table.
const FILE_LABELS: Record<string, { label: string; name: string }> = {
  csv: { label: 'CSV', name: 'CSV files' },
  json: { label: 'JSON', name: 'JSON files' },
  jsonl: { label: 'JSONL', name: 'JSON Lines files' },
  parquet: { label: 'PQ', name: 'Parquet files' },
}
// The label's size in the 24-unit grid, by its length, so the longest still fits the band.
const LABEL_SIZES = [7, 7, 7, 7, 5.6, 4.6]

// A page with the format in a band across it. It says what the row says nowhere else, so it is
// named (role img), unlike the connector icons.
export function FileIcon({ format }: { format: string }) {
  const { label, name } = FILE_LABELS[format]
  return (
    <svg className="file-icon" viewBox="0 0 24 24" role="img" aria-label={name} data-format={format}>
      <path d="M6 2.5h8l4 4v15h-12Z" />
      <path d="M14 2.5v4h4" />
      <rect className="band" x="2.5" y="11" width="19" height="7.5" rx="1.5" />
      <text x="12" y="16.6" textAnchor="middle" fontSize={LABEL_SIZES[label.length]}>
        {label}
      </text>
    </svg>
  )
}

// What a pipeline reads from: a page with its file format for files, else its connector's kind
// (a Delta table is a table; a folder read before formats were a pipeline's setting has none).
export function SourceIcon({
  connector,
  fileFormat,
}: {
  connector: string | null | undefined
  fileFormat: unknown
}) {
  if (
    connector &&
    KINDS[connector] === 'storage' &&
    typeof fileFormat === 'string' &&
    Object.hasOwn(FILE_LABELS, fileFormat)
  )
    return <FileIcon format={fileFormat} />
  if (fileFormat === 'delta') return <ConnectorIcon connector={connector} kind="database" />
  return <ConnectorIcon connector={connector} />
}

// `kind` overrides the connector's own, for what it reads rather than what it is (a Delta table
// in Blob Storage is a table).
export default function ConnectorIcon({
  connector,
  kind: given,
}: {
  connector: string | null | undefined
  kind?: keyof typeof GLYPHS
}) {
  const kind = given ?? (connector && Object.hasOwn(KINDS, connector) ? KINDS[connector] : 'plug')
  return (
    <svg
      className="connector-icon"
      viewBox="0 0 24 24"
      aria-hidden="true"
      data-connector={connector ?? ''}
      data-kind={kind}
    >
      {GLYPHS[kind]}
    </svg>
  )
}
