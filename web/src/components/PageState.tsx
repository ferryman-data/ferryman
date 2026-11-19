import type { ReactNode } from 'react'
import Breadcrumb, { type Crumb } from './Breadcrumb'
import ErrorText from './ErrorText'
import { SkeletonBlock } from './Skeleton'

// A detail, edit or new page before what it shows has loaded, or when it couldn't load: headed
// by its section, linked, so the page has its one h1 from the first render and a way back.
// Loading, it shows the page's own shape (`loading`, an edit page's `FormSkeleton`).
export default function PageState({
  section,
  error,
  loading,
}: {
  section: Crumb
  error: string | null
  loading?: ReactNode
}) {
  return (
    <div>
      <div className="page-head">
        <Breadcrumb trail={[section]} />
      </div>
      {error ? <ErrorText>{error}</ErrorText> : (loading ?? <SkeletonBlock lines={6} />)}
    </div>
  )
}
