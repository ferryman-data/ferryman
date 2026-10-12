import { Fragment } from 'react'
import { Link } from 'react-router-dom'

export interface Crumb {
  label: string
  to?: string
}

// Every detail, edit and new page heads itself Section / Object / Action.
export default function Breadcrumb({ trail }: { trail: Crumb[] }) {
  return (
    <h2 className="crumbs">
      {trail.map((c, i) => (
        <Fragment key={i}>
          {i > 0 && (
            <span className="sep" aria-hidden="true">
              /
            </span>
          )}
          {c.to && i < trail.length - 1 ? (
            <Link to={c.to} className="link">
              {c.label}
            </Link>
          ) : (
            <span aria-current={i === trail.length - 1 ? 'page' : undefined}>{c.label}</span>
          )}
        </Fragment>
      ))}
    </h2>
  )
}
