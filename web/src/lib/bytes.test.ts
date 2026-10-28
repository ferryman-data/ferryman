import { describe, expect, it } from 'vitest'
import type { ConnectorCatalogEntry } from '../api/client'
import { byteLength, nameLimit } from './bytes'

describe('byteLength', () => {
  it('counts ASCII one byte a character', () => {
    expect(byteLength('orders')).toBe(6)
    expect(byteLength('')).toBe(0)
  })

  it('counts UTF-8 bytes, as a database does, not characters', () => {
    expect(byteLength('é')).toBe(2)
    expect(byteLength('日本')).toBe(6)
    expect(byteLength('😀')).toBe(4)
  })
})

describe('nameLimit', () => {
  const entry = (over: Partial<ConnectorCatalogEntry>) => over as ConnectorCatalogEntry

  it("counts Postgres's names in UTF-8 bytes and SQL Server's in UTF-16 units", () => {
    const pg = nameLimit(entry({ max_name_bytes: 63 }))!
    expect([pg.max, pg.unit, pg.size('é')]).toEqual([63, 'bytes', 2])
    const mssql = nameLimit(entry({ max_name_chars: 128 }))!
    expect([mssql.max, mssql.unit, mssql.size('é'), mssql.size('😀')]).toEqual([128, 'characters', 1, 2])
  })

  it('has no limit for a destination that states none', () => {
    expect(nameLimit(entry({}))).toBeNull()
    expect(nameLimit(null)).toBeNull()
  })
})
