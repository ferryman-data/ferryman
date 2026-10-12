import { Link } from 'react-router-dom'

export default function NotFound() {
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Page not found</h2>
          <span className="subtitle">Nothing lives at this address — the link may be stale or mistyped.</span>
        </div>
      </div>
      <Link to="/" className="btn">
        Go to the overview
      </Link>
    </div>
  )
}
