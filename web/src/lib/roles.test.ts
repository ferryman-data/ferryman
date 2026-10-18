import { describe, expect, it } from 'vitest'
import { canGrant, groupPermissions, withImplied, withoutDependents } from './roles'
import type { PermissionInfo, Role } from '../api/client'

const info = (permission: string, implies: string[] = []): PermissionInfo => ({
  permission,
  description: `${permission} text`,
  implies,
})

const catalog = [
  info('pipelines:view', ['runs:view']),
  info('pipelines:update', ['pipelines:view']),
  info('pipelines:delete', ['pipelines:view']),
  info('runs:view'),
  info('users:create', ['users:view', 'roles:view']),
  info('users:view'),
  info('roles:view'),
  info('audit:view'),
]

describe('groupPermissions', () => {
  it('groups by resource in a fixed order, view first', () => {
    const groups = groupPermissions(catalog)
    expect(groups.map((g) => g.label)).toEqual(['Pipelines', 'Runs', 'Users', 'Roles', 'Audit log'])
    expect(groups[0].items.map((i) => i.permission)).toEqual([
      'pipelines:view',
      'pipelines:update',
      'pipelines:delete',
    ])
    expect(groups[2].items.map((i) => i.permission)).toEqual(['users:view', 'users:create'])
  })

  it('orders actions as people think of them, whatever order the server sends', () => {
    const shuffled = ['delete', 'operate', 'update', 'view', 'create'].map((a) => info(`pipelines:${a}`))
    expect(groupPermissions(shuffled)[0].items.map((i) => i.permission)).toEqual([
      'pipelines:view',
      'pipelines:create',
      'pipelines:update',
      'pipelines:operate',
      'pipelines:delete',
    ])
    const users = ['delete', 'set_role', 'update', 'create', 'view'].map((a) => info(`users:${a}`))
    expect(groupPermissions(users)[0].items.map((i) => i.permission)).toEqual([
      'users:view',
      'users:create',
      'users:update',
      'users:set_role',
      'users:delete',
    ])
  })

  it('shows a resource it has no label for under its own name, after the rest', () => {
    const groups = groupPermissions([...catalog, info('widgets:view')])
    expect(groups[groups.length - 1].label).toBe('widgets')
  })
})

describe('withImplied', () => {
  it('adds what a permission needs, all the way down', () => {
    expect([...withImplied(new Set(), 'pipelines:update', catalog)].sort()).toEqual([
      'pipelines:update',
      'pipelines:view',
      'runs:view',
    ])
  })

  it('adds several at once', () => {
    expect([...withImplied(new Set(['audit:view']), 'users:create', catalog)].sort()).toEqual([
      'audit:view',
      'roles:view',
      'users:create',
      'users:view',
    ])
  })

  it('does not change the set it was given', () => {
    const before = new Set(['runs:view'])
    withImplied(before, 'pipelines:update', catalog)
    expect([...before]).toEqual(['runs:view'])
  })
})

describe('withoutDependents', () => {
  it('removes a permission and everything that needs it', () => {
    const all = new Set(['pipelines:view', 'pipelines:update', 'pipelines:delete', 'runs:view'])
    expect([...withoutDependents(all, 'pipelines:view', catalog)].sort()).toEqual(['runs:view'])
  })

  it('removes needing permissions through a chain', () => {
    const all = new Set(['runs:view', 'pipelines:view', 'pipelines:update'])
    expect([...withoutDependents(all, 'runs:view', catalog)]).toEqual([])
  })

  it('leaves unrelated permissions alone', () => {
    const all = new Set(['pipelines:view', 'runs:view', 'audit:view'])
    expect([...withoutDependents(all, 'pipelines:view', catalog)].sort()).toEqual(['audit:view', 'runs:view'])
  })
})

describe('canGrant', () => {
  const role = (permissions: string[]) => ({ permissions }) as Role

  it('allows a role that holds no more than you do', () => {
    expect(canGrant(role(['runs:view']), ['runs:view', 'pipelines:view'])).toBe(true)
    expect(canGrant(role([]), [])).toBe(true)
  })

  it('refuses one that holds anything you do not', () => {
    expect(canGrant(role(['runs:view', 'audit:view']), ['runs:view'])).toBe(false)
  })
})
