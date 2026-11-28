import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import ConnectorIcon, { SourceIcon } from './ConnectorIcon'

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
    // A warehouse is a relational database too.
    expect(drawn('snowflake')).toHaveAttribute('data-kind', 'database')
    expect(drawn('mysql').innerHTML).toBe(postgres.innerHTML)
    expect(azureblob).toHaveAttribute('data-kind', 'storage')
    expect(azureblob.innerHTML).not.toBe(postgres.innerHTML)
    // Every file store is the same glyph.
    expect(drawn('s3').innerHTML).toBe(azureblob.innerHTML)
    for (const svg of [postgres, azuresql, azureblob]) {
      expect(svg).toHaveAttribute('aria-hidden', 'true')
      expect(svg).toHaveClass('connector-icon')
    }
  })

  it('draws a document database as its own kind', () => {
    const cosmos = drawn('azurecosmos')
    expect(cosmos).toHaveAttribute('data-kind', 'documents')
    for (const other of ['postgres', 'azureblob', 'mongodb']) {
      expect(cosmos.innerHTML).not.toBe(drawn(other).innerHTML)
    }
  })

  it("gives a connector it doesn't know, or none, the plug", () => {
    for (const connector of ['mongodb', null, 'toString']) {
      expect(drawn(connector)).toHaveAttribute('data-kind', 'plug')
    }
    expect(drawn('mongodb').innerHTML).not.toBe(drawn('postgres').innerHTML)
  })
})

describe('SourceIcon', () => {
  const source = (connector: string | null, fileFormat: unknown) =>
    render(<SourceIcon connector={connector} fileFormat={fileFormat} />).container.querySelector('svg')!

  it.each([
    ['csv', 'CSV', 'CSV files'],
    ['json', 'JSON', 'JSON files'],
    ['jsonl', 'JSONL', 'JSON Lines files'],
    ['parquet', 'PQ', 'Parquet files'],
  ])('shows files read as %s as a page labeled %s, named for assistive tech', (format, label, name) => {
    const svg = source('azureblob', format)
    expect(svg).toHaveClass('file-icon')
    expect(svg).toHaveTextContent(label)
    expect(svg).toHaveAttribute('role', 'img')
    expect(svg).toHaveAccessibleName(name)
  })

  it('shows a Delta table as a table, and a folder with no saved format as storage', () => {
    expect(source('azureblob', 'delta')).toHaveAttribute('data-kind', 'database')
    expect(source('azureblob', 'delta')).toHaveAttribute('data-connector', 'azureblob')
    expect(source('azureblob', undefined)).toHaveAttribute('data-kind', 'storage')
    expect(source('azureblob', 'toString')).toHaveAttribute('data-kind', 'storage')
  })

  it('shows a database source as its connector, whatever its read options say', () => {
    expect(source('postgres', 'csv')).toHaveAttribute('data-kind', 'database')
  })
})
