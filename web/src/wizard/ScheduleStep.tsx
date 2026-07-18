import { useState } from 'react'
import type { CatalogOptions, Connection, ValidateResult } from '../api/client'
import { INTERVAL_PRESETS, toSeconds } from '../lib/schedule'

interface Props {
  options: CatalogOptions
  scheduleType: string
  intervalSeconds: number
  name: string
  sourceConn?: Connection
  destConn?: Connection
  stream: string
  readStrategy: string
  writeMode: string
  deleteStrategy: string
  primaryKey: string[]
  validation: ValidateResult | null
  validationWarning: string | null
  onScheduleType: (v: string) => void
  onInterval: (s: number) => void
  onName: (v: string) => void
}

export default function ScheduleStep(p: Props) {
  const [customValue, setCustomValue] = useState('')
  const [unit, setUnit] = useState<'minutes' | 'hours'>('minutes')

  const applyCustom = (value: string, u: 'minutes' | 'hours') => {
    setCustomValue(value)
    setUnit(u)
    const n = Number(value)
    if (value !== '' && Number.isFinite(n) && n > 0) p.onInterval(toSeconds(n, u))
  }

  return (
    <>
      {p.options.schedule_types
        .filter((o) => o.value !== 'MANUAL')
        .map((o) => (
          <label key={o.value} className={p.scheduleType === o.value ? 'option-card on' : 'option-card'}>
            <input
              type="radio"
              name="schedule"
              checked={p.scheduleType === o.value}
              onChange={() => p.onScheduleType(o.value)}
            />
            <span>
              <span className="t mono">{o.value}</span>
              <span className="d">{o.description}</span>
            </span>
          </label>
        ))}
      {p.scheduleType === 'FIXED_INTERVAL' && (
        <div className="interval">
          <div className="label">Run every</div>
          <div className="chip-presets">
            {INTERVAL_PRESETS.map((pr) => (
              <button
                key={pr.seconds}
                type="button"
                className={customValue === '' && p.intervalSeconds === pr.seconds ? 'preset on' : 'preset'}
                onClick={() => {
                  setCustomValue('')
                  p.onInterval(pr.seconds)
                }}
              >
                {pr.label}
              </button>
            ))}
          </div>
          <div className="field-pair">
            <label>
              Custom
              <input
                type="number"
                min={1}
                placeholder="—"
                value={customValue}
                onChange={(e) => applyCustom(e.target.value, unit)}
              />
            </label>
            <label>
              Unit
              <select
                value={unit}
                onChange={(e) => applyCustom(customValue, e.target.value as 'minutes' | 'hours')}
              >
                <option value="minutes">minutes</option>
                <option value="hours">hours</option>
              </select>
            </label>
          </div>
        </div>
      )}

      <label>
        Pipeline name
        <input value={p.name} onChange={(e) => p.onName(e.target.value)} required />
      </label>

      <div className="summary">
        <div className="spec">
          <span className="node">
            {p.sourceConn?.name}.{p.stream}
          </span>
          <span className="arrow">→</span>
          <span className="node">{p.destConn?.name}</span>
        </div>
        <dl className="kv">
          <div>
            <dt className="muted">Read</dt>
            <dd className="mono">{p.readStrategy}</dd>
          </div>
          <div>
            <dt className="muted">Write</dt>
            <dd className="mono">{p.writeMode}</dd>
          </div>
          <div>
            <dt className="muted">Deletes</dt>
            <dd className="mono">{p.deleteStrategy}</dd>
          </div>
          <div>
            <dt className="muted">Primary key</dt>
            <dd className="mono">{p.primaryKey.join(', ')}</dd>
          </div>
          <div>
            <dt className="muted">Schedule</dt>
            <dd className="mono">
              {p.scheduleType}
              {p.scheduleType === 'FIXED_INTERVAL' ? ` · ${p.intervalSeconds}s` : ''}
            </dd>
          </div>
        </dl>
      </div>
      {p.validation && (
        <p className={p.validation.valid ? 'ok' : 'error'}>
          {p.validation.valid ? '✓ Pre-flight passed' : `✕ ${p.validation.errors.join('; ')}`}
        </p>
      )}
      {p.validationWarning && <p className="muted small">{p.validationWarning}</p>}
    </>
  )
}
