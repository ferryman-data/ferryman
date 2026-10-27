import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ConnectorIcon from './ConnectorIcon'

const drawn = (connector: string | null) => {
  const { container } = render(<ConnectorIcon connector={connector} />)
  return container.querySelector('svg')!
}

describe('ConnectorIcon', () => {
  it('draws the kind of system, the same for every product of that kind', () => {
    const postgres = drawn('postgres')
    const azuresql = drawn('azuresql')
    const azureblob = drawn('azureblob')
    expect(postgres).toHaveAttribute('data-kind', 'database')
    expect(azuresql).toHaveAttribute('data-kind', 'database')
    expect(azuresql.innerHTML).toBe(postgres.innerHTML)
    expect(azureblob).toHaveAttribute('data-kind', 'storage')
    expect(azureblob.innerHTML).not.toBe(postgres.innerHTML)
    for (const svg of [postgres, azuresql, azureblob]) {
      expect(svg).toHaveAttribute('aria-hidden', 'true')
      expect(svg).toHaveClass('connector-icon')
    }
  })

  it("gives a connector it doesn't know, or none, the plug", () => {
    for (const connector of ['snowflake', null, 'toString']) {
      expect(drawn(connector)).toHaveAttribute('data-kind', 'plug')
    }
    expect(drawn('snowflake').innerHTML).not.toBe(drawn('postgres').innerHTML)
  })
})
