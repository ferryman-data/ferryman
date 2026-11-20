import { describe, expect, it } from 'vitest'
import contract from './names.contract.json'
import { upperSnake } from './names'

// The engine's cases (engine/tests/connectors/test_names.py writes the file): the default table
// name the wizard shows is the one the engine would write.
describe('upperSnake', () => {
  it.each(contract.map((c) => [c.name, c.upper_snake] as const))('%j is %j', (name, expected) => {
    expect(upperSnake(name)).toBe(expected)
  })
})
