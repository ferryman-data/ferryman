import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client'
import { useCan } from '../auth/permissions'

// API keys belong to the tenant and outlive the user who made them, so resetting a compromised
// account or deleting a departed one leaves their keys working. Said where that happens.
export default function KeysMadeBy({ userId }: { userId: string }) {
  const can = useCan()
  const mayView = can('api_keys:view')
  const [names, setNames] = useState<string[] | null>(null)
  const [failed, setFailed] = useState(false)

  useEffect(() => {
    if (!mayView) return
    let live = true
    api
      .listApiKeys()
      .then((keys) => {
        if (!live) return
        setNames(keys.filter((k) => k.created_by_id === userId && !k.expired).map((k) => k.name))
        setFailed(false)
      })
      .catch(() => {
        if (!live) return
        setNames(null)
        setFailed(true)
      })
    return () => {
      live = false
    }
  }, [mayView, userId])

  if (!mayView)
    return (
      <p className="muted small" role="note">
        API keys this user created keep working; someone who can see API keys should review them.
      </p>
    )
  if (failed)
    return (
      <p className="muted small" role="note">
        Any API keys this user created keep working, and they could not be loaded here.{' '}
        <Link to={`/admin/api-keys?created_by=${encodeURIComponent(userId)}`}>Review them</Link>.
      </p>
    )
  if (!names || names.length === 0) return null
  return (
    <p className="muted small" role="note">
      {names.length === 1 ? 'Their API key keeps working: ' : 'Their API keys keep working: '}
      <strong>{names.join(', ')}</strong>.{' '}
      <Link to={`/admin/api-keys?created_by=${encodeURIComponent(userId)}`}>
        {names.length === 1 ? 'Review it' : 'Review them'}
      </Link>{' '}
      and revoke or rotate what they shouldn't keep.
    </p>
  )
}
