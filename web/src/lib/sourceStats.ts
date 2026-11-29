import type { PartitionStats, SourceStats } from '../api/client'
import { sizeText } from './destinationCatalog'

// What the source said of the stream's size as a run read it (Run.source_stats), in words.

const count = (n: number, one: string, many: string) => `${n.toLocaleString('en-US')} ${n === 1 ? one : many}`
const kb = (n: number) => sizeText(n * 1024)

export function sourceStatsLines(stats: SourceStats): string[] {
  const whole: string[] = []
  if (stats.documents != null) whole.push(count(stats.documents, 'document', 'documents'))
  if (stats.size_kb != null) {
    const data = stats.documents_kb != null ? ` (${kb(stats.documents_kb)} of it documents)` : ''
    whole.push(`${kb(stats.size_kb)}${data}`)
  }
  const partitions = stats.partitions ?? []
  if (partitions.length > 0) whole.push(count(partitions.length, 'partition', 'partitions'))
  const lines = whole.length > 0 ? [whole.join(' · ')] : []
  // One partition is the container: its line is given only for what the container's doesn't say.
  const [only] = partitions
  const adds =
    partitions.length > 1 ||
    (only != null &&
      (only.largest_key_kb != null ||
        (only.documents != null && stats.documents == null) ||
        (only.size_kb != null && stats.size_kb == null)))
  if (adds) lines.push(...partitions.map(partitionLine))
  if (stats.request_units != null) {
    const units = stats.request_units.toLocaleString('en-US', { maximumFractionDigits: 2 })
    lines.push(`This run's reads were charged ${units} request units`)
  }
  return lines
}

function partitionLine(p: PartitionStats): string {
  const parts: string[] = []
  if (p.documents != null) parts.push(count(p.documents, 'document', 'documents'))
  if (p.size_kb != null) parts.push(kb(p.size_kb))
  if (p.largest_key_kb != null) parts.push(`largest partition key ${kb(p.largest_key_kb)}`)
  return `Partition ${p.id}: ${parts.join(' · ') || 'no figures'}`
}
