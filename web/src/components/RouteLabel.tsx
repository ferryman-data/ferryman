import { Link } from 'react-router-dom'
import type { RouteEnd } from '../lib/target'

// The route in one form everywhere (pipeline detail, the edit form, the wizard's review): each
// end is its connection, then the namespace and table inside it. A connection is joined with
// "·" and a table to its namespace with its connector's separator (lib/target.ts:placeText),
// so the two don't read alike.
export default function RouteLabel({ from, to }: { from: RouteEnd; to: RouteEnd }) {
  return (
    <div className="spec">
      <End end={from} />
      <svg className="arrow" viewBox="0 0 24 16" role="img" aria-label="to">
        <path d="M2 8h18M15 3l5 5-5 5" />
      </svg>
      <End end={to} />
    </div>
  )
}

function End({ end }: { end: RouteEnd }) {
  return (
    <span className="route-end">
      {end.href ? (
        <Link to={end.href} className="node">
          {end.connection}
        </Link>
      ) : (
        <span className="node">{end.connection}</span>
      )}
      {end.place && (
        <>
          <span className="sep" aria-hidden="true">
            ·
          </span>
          <span className="place">{end.place}</span>
        </>
      )}
    </span>
  )
}
