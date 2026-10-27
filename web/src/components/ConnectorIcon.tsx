// A connector's icon: the kind of system it connects to, the same for every product of that kind,
// drawn in the app's own line style rather than a vendor's logo (Microsoft's icon terms allow
// Azure's product icons only in diagrams, training and documentation). Keyed by the connector's
// name (`Connection.connector`, the catalog's `name`); one the SPA doesn't know gets a plug.
// Decorative: the name or connector is always beside it.
const KINDS: Record<string, 'database' | 'storage'> = {
  postgres: 'database',
  azuresql: 'database',
  azureblob: 'storage',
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
  plug: (
    <>
      <path d="M9 3v4M15 3v4" />
      <path d="M7 7h10v4a5 5 0 0 1-10 0Z" />
      <path d="M12 16v5" />
    </>
  ),
}

export default function ConnectorIcon({ connector }: { connector: string | null | undefined }) {
  const kind = connector && Object.hasOwn(KINDS, connector) ? KINDS[connector] : 'plug'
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
