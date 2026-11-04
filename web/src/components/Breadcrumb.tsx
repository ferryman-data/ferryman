import { Fragment } from 'react'
import { Link } from 'react-router-dom'

export interface Crumb {
  label: string
  to?: string
}

// Every detail, edit and new page heads itself Section / Object / Action, the action only on a
// page that is one (/…/:id/edit, /…/new); an object's own page (/…/:id) is Section / Object, even
// where it edits in place. A crumb with a page of its own links to it; while a page loads, its
// section alone heads it, linked (PageState).
export default function Breadcrumb({ trail }: { trail: Crumb[] }) {
  return (
    <h1 className="crumbs">
      {trail.map((c, i) => (
        <Fragment key={i}>
          {i > 0 && (
            <span className="sep" aria-hidden="true">
              /
            </span>
          )}
          {c.to ? (
            <Link to={c.to} className="link">
              {c.label}
            </Link>
          ) : (
            <span aria-current={i === trail.length - 1 ? 'page' : undefined}>{c.label}</span>
          )}
        </Fragment>
      ))}
    </h1>
  )
}
