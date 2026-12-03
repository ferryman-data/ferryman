// The sign-in page's left half, from 1024px: the product's promise in large type over a small
// picture of what it does, sources carried along moving lines to a warehouse. Decoration: the
// card says the same sentence to assistive tech, and the names here are examples, not data.
const SOURCES = [
  { name: 'Shop database', note: 'PostgreSQL · 5 tables' },
  { name: 'Legacy CRM', note: 'MySQL · 2 tables' },
  { name: 'Events folder', note: 'Amazon S3 · Parquet' },
]
// Each source's line to the warehouse, in the stage's own box (index.css .login-stage).
const LINES = ['M172 30 C250 30 238 116 316 116', 'M172 116 L316 116', 'M172 202 C250 202 238 116 316 116']

export default function LoginArt({ tagline }: { tagline: string }) {
  return (
    <div className="login-art" aria-hidden="true">
      <p className="login-headline">{tagline}</p>
      <div className="login-stage">
        <svg viewBox="0 0 488 232" preserveAspectRatio="none">
          {LINES.map((d) => (
            <path key={d} d={d} />
          ))}
        </svg>
        {SOURCES.map((s) => (
          <div key={s.name} className="login-node">
            {s.name}
            <small>{s.note}</small>
          </div>
        ))}
        <div className="login-node end">
          Warehouse
          <small>Snowflake · 8 pipelines</small>
          <span className="pill ok">All succeeded</span>
        </div>
      </div>
    </div>
  )
}
