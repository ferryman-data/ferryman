import { Component, Suspense, type ReactNode } from 'react'
import Notice from './Notice'

// What React shows in place of its children when rendering them failed. Without one React takes
// the whole app off the page, and an error in one chart left a blank window. Its owner's `key`
// starts it again.
export default class ErrorBoundary extends Component<
  { fallback: ReactNode; children: ReactNode },
  { failed: boolean }
> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? this.props.fallback : this.props.children
  }
}

// A page left open across an upgrade asks for files the new version doesn't have, and a file that
// failed to load is not asked for again (`lazy` keeps the failure): a reload is the way on.
function CouldNotShow({ title }: { title: string }) {
  return (
    <Notice
      tone="warn"
      role="alert"
      title={title}
      action={
        <button type="button" className="btn-ghost" onClick={() => window.location.reload()}>
          Reload
        </button>
      }
    >
      Ferryman may have been upgraded since this page was opened. Reload it to get the current version.
    </Notice>
  )
}

export function PageBoundary({ children }: { children: ReactNode }) {
  return (
    <ErrorBoundary
      fallback={
        <div>
          <div className="page-head">
            <div className="titles">
              <h1>Something went wrong</h1>
            </div>
          </div>
          <CouldNotShow title="This page could not be shown" />
        </div>
      }
    >
      {children}
    </ErrorBoundary>
  )
}

// A chart loaded when it is first drawn: `loading` until its file arrives, and if that or the
// drawing fails, the rest of the page stays.
export function ChartBoundary({ loading, children }: { loading: ReactNode; children: ReactNode }) {
  return (
    <ErrorBoundary fallback={<CouldNotShow title="The charts could not be shown" />}>
      <Suspense fallback={loading}>{children}</Suspense>
    </ErrorBoundary>
  )
}
