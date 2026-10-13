import type { CatalogOptions, Connection, ValidateResult } from '../api/client'
import ScheduleFields from '../components/ScheduleFields'
import { buildScheduleConfig, scheduleText } from '../lib/schedule'

interface Props {
  options: CatalogOptions
  scheduleType: string
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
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
  onSla: (s: number) => void
  onMinInterval: (s: number) => void
  onName: (v: string) => void
}

export default function ScheduleStep(p: Props) {
  return (
    <>
      <ScheduleFields
        options={p.options}
        scheduleType={p.scheduleType}
        intervalSeconds={p.intervalSeconds}
        slaSeconds={p.slaSeconds}
        minIntervalSeconds={p.minIntervalSeconds}
        onScheduleType={p.onScheduleType}
        onInterval={p.onInterval}
        onSla={p.onSla}
        onMinInterval={p.onMinInterval}
      />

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
            <dd>
              {scheduleText(
                p.scheduleType,
                buildScheduleConfig(p.scheduleType, {
                  intervalSeconds: p.intervalSeconds,
                  slaSeconds: p.slaSeconds,
                  minIntervalSeconds: p.minIntervalSeconds,
                }),
              )}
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
