import { useState } from 'react'
import type { PermissionInfo } from '../api/client'
import { alsoMoved, groupPermissions, withImplied, withoutDependents } from '../lib/roles'

interface Props {
  catalog: PermissionInfo[]
  perms: Set<string>
  onChange: (next: Set<string>) => void
  // The viewer's own permissions: a box for one they don't hold is disabled, described by noteId.
  mine: readonly string[]
  noteId: string
  // Every box disabled: a role that can only be read.
  locked?: boolean
}

// The boxes a role or an API key is given. Ticking one ticks what it needs and unticking one
// unticks what needs it; the line under the grid names the boxes that moved by themselves.
export default function PermissionGrid({ catalog, perms, onChange, mine, noteId, locked = false }: Props) {
  // Which other boxes the last tick moved, and why.
  const [moved, setMoved] = useState<string | null>(null)

  const toggle = (permission: string) => {
    const next = perms.has(permission)
      ? withoutDependents(perms, permission, catalog)
      : withImplied(perms, permission, catalog)
    onChange(next)
    setMoved(alsoMoved(perms, next, permission, catalog))
  }

  return (
    <div>
      <div className="perm-groups">
        {groupPermissions(catalog).map((group) => (
          <fieldset key={group.label} className="perm-group">
            <legend>{group.label}</legend>
            {group.items.map((item) => (
              <label key={item.permission} className="perm">
                <input
                  type="checkbox"
                  aria-label={item.description}
                  checked={perms.has(item.permission)}
                  disabled={locked || !mine.includes(item.permission)}
                  aria-describedby={!locked && !mine.includes(item.permission) ? noteId : undefined}
                  onChange={() => toggle(item.permission)}
                />
                <span>{item.description}</span>
              </label>
            ))}
          </fieldset>
        ))}
      </div>
      {/* Always here, empty until a tick moves other boxes: a status that arrives already
          holding its text is not reliably announced. */}
      <p className="muted small perm-moved" role="status">
        {moved}
      </p>
    </div>
  )
}
