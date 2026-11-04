import Breadcrumb, { type Crumb } from './Breadcrumb'

// A detail, edit or new page before what it shows has loaded, or when it couldn't load: headed
// by its section, linked, so the page has its one h1 from the first render and a way back.
export default function PageState({ section, error }: { section: Crumb; error: string | null }) {
  return (
    <div>
      <div className="page-head">
        <Breadcrumb trail={[section]} />
      </div>
      {error ? <p className="error">{error}</p> : <div className="muted">Loading…</div>}
    </div>
  )
}
