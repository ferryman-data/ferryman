import { renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { canDo, useCan } from './permissions'
import contract from './permissions.contract.json'
import { signInAs } from '../test/signIn'

afterEach(() => vi.restoreAllMocks())

describe('canDo', () => {
  it('is true only for a permission the user holds', () => {
    const user = { permissions: ['pipelines:view'] }
    expect(canDo(user, 'pipelines:view')).toBe(true)
    expect(canDo(user, 'pipelines:delete')).toBe(false)
  })

  it('denies when nobody is signed in or the user carries no list', () => {
    expect(canDo(null, 'pipelines:view')).toBe(false)
    expect(canDo(undefined, 'pipelines:view')).toBe(false)
    expect(canDo({} as never, 'pipelines:view')).toBe(false)
  })

  it('does not match on a prefix', () => {
    expect(canDo({ permissions: ['pipelines:view'] }, 'pipelines')).toBe(false)
    expect(canDo({ permissions: ['pipelines:view'] }, 'pipelines:vie')).toBe(false)
  })
})

describe('useCan', () => {
  it('answers for the signed-in user', () => {
    signInAs('MEMBER')
    const { result } = renderHook(() => useCan())
    expect(result.current('pipelines:operate')).toBe(true)
    expect(result.current('pipelines:delete')).toBe(false)
  })
})

describe('the roles the tests sign in as', () => {
  it('are the server contract', () => {
    expect(contract.roles.ADMIN).toEqual(contract.all)
    expect(contract.roles.MEMBER).not.toContain('pipelines:delete')
    expect(contract.roles.MEMBER).toContain('pipelines:operate')
  })
})
