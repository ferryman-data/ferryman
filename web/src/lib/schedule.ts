export const INTERVAL_PRESETS = [
  { label: '15m', seconds: 900 },
  { label: '30m', seconds: 1800 },
  { label: '1h', seconds: 3600 },
  { label: '6h', seconds: 21600 },
  { label: '24h', seconds: 86400 },
]

export function toSeconds(value: number, unit: 'minutes' | 'hours'): number {
  return Math.max(60, Math.round(value * (unit === 'minutes' ? 60 : 3600)))
}

export function suggestName(stream: string, destName: string): string {
  return stream && destName ? `${stream} → ${destName}` : ''
}
