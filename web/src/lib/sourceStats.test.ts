import { describe, expect, it } from 'vitest'
import { sourceStatsLines } from './sourceStats'

describe('sourceStatsLines', () => {
  it('says the container whole, then each partition', () => {
    expect(
      sourceStatsLines({
        documents: 150530,
        documents_kb: 2048,
        size_kb: 4096,
        partitions: [
          { id: '0', documents: 42807, size_kb: 1024 },
          { id: '1', documents: 1, size_kb: 3072, largest_key_kb: 2048 },
        ],
      }),
    ).toEqual([
      '150,530 documents · 4.0 MB (2.0 MB of it documents) · 2 partitions',
      'Partition 0: 42,807 documents · 1.0 MB',
      'Partition 1: 1 document · 3.0 MB · largest partition key 2.0 MB',
    ])
  })

  it('gives one partition no line of its own', () => {
    expect(
      sourceStatsLines({ documents: 5, size_kb: 80, partitions: [{ id: '0', documents: 5 }] }),
    ).toHaveLength(1)
  })

  it('gives one partition its line when that says more than the container', () => {
    expect(
      sourceStatsLines({ documents: 5, partitions: [{ id: '0', documents: 5, largest_key_kb: 1024 }] }),
    ).toEqual(['5 documents · 1 partition', 'Partition 0: 5 documents · largest partition key 1.0 MB'])
    expect(sourceStatsLines({ partitions: [{ id: '0', size_kb: 1024 }] })).toEqual([
      '1 partition',
      'Partition 0: 1.0 MB',
    ])
  })

  it('says only what it was given', () => {
    expect(sourceStatsLines({ documents: 1 })).toEqual(['1 document'])
    expect(sourceStatsLines({})).toEqual([])
  })

  it("says last what the run's own reads were charged", () => {
    expect(sourceStatsLines({ documents: 1, request_units: 12345.678 })).toEqual([
      '1 document',
      "This run's reads were charged 12,345.68 request units",
    ])
  })
})
