import { describe, expect, it } from 'vitest'
import { navItemsFor } from './Layout'

describe('navItemsFor', () => {
  it('adds the Admin entry only for admins', () => {
    expect(navItemsFor('ADMIN').map((n) => n.label)).toContain('Admin')
    expect(navItemsFor('MEMBER').map((n) => n.label)).not.toContain('Admin')
    expect(navItemsFor(undefined).map((n) => n.label)).not.toContain('Admin')
  })

  it('always includes the core sections', () => {
    expect(navItemsFor('MEMBER').map((n) => n.label)).toEqual([
      'Overview',
      'Pipelines',
      'Connections',
      'Runs',
    ])
  })
})
