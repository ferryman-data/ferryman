import type { CatalogOptions, ValidateResult } from '../api/client'
import { CheckIcon, CloseIcon } from '../components/ActionIcons'
import { DataLossReview } from '../components/DataLoss'
import RouteLabel from '../components/RouteLabel'
import ScheduleFields, { RetryFields, RunTimeoutField } from '../components/ScheduleFields'
import type { RouteEnd } from '../lib/target'
import { buildScheduleConfig, retryText, rowCapText, runTimeoutText, scheduleText } from '../lib/schedule'
import type { TimedSchedule } from '../lib/schedule'
import { behaviorName, behaviorTagClass } from '../lib/behaviorTags'
import { unverifiedReason } from '../lib/key'
import type { UnverifiedKey } from '../lib/key'
import { lineageColumns } from '../lib/lineage'

interface Props {
  options: CatalogOptions
  scheduleType: string
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
  timed: TimedSchedule
  runTimeoutSeconds: number | null
  maxRetries: number
  retryDelaySeconds: number
  // Shown for INCREMENTAL only, the one read it caps.
  maxRowsPerRun: number | null
  name: string
  // Where the data comes from and where it goes: connection, then namespace and table.
  from: RouteEnd
  to: RouteEnd
  readStrategy: string
  writeMode: string
  deleteStrategy: string
  typeChange: string
  lineage: string[]
  primaryKey: string[]
  // The kind of unverified key the user accepted on the key step (lib/key.ts); null: proved.
  unverifiedKey?: UnverifiedKey | null
  // The columns copied when some are left out; null: every column, any added later too.
  copiedColumns: string[] | null
  // The destination's other choices in words (Snowflake's names: "Upper snake case").
  // The source's read settings as chosen on Route, in the words the pipeline's page says them
  // (a folder's file format, Files per run). Empty for a source with none.
  readSettings: string
  targetSettings: { label: string; value: string }[]
  validation: ValidateResult | null
  validationWarning: string | null
  // Whether the user accepted pre-flight's data loss, for this answer.
  lossAccepted: boolean
  onLossAccepted: (accepted: boolean) => void
  onScheduleType: (v: string) => void
  onInterval: (s: number) => void
  onSla: (s: number) => void
  onMinInterval: (s: number) => void
  onTimed: (t: TimedSchedule) => void
  onRunTimeout: (s: number | null) => void
  onMaxRetries: (n: number) => void
  onRetryDelay: (s: number) => void
  onName: (v: string) => void
}

export default function ScheduleStep(p: Props) {
  return (
    <>
      <label>
        <span>
          Pipeline name<span aria-hidden="true"> *</span>
        </span>
        <input value={p.name} maxLength={255} onChange={(e) => p.onName(e.target.value)} required />
      </label>

      <ScheduleFields
        options={p.options}
        scheduleType={p.scheduleType}
        intervalSeconds={p.intervalSeconds}
        slaSeconds={p.slaSeconds}
        minIntervalSeconds={p.minIntervalSeconds}
        timed={p.timed}
        onTimed={p.onTimed}
        onScheduleType={p.onScheduleType}
        onInterval={p.onInterval}
        onSla={p.onSla}
        onMinInterval={p.onMinInterval}
      />
      <RunTimeoutField options={p.options} seconds={p.runTimeoutSeconds} onChange={p.onRunTimeout} />
      <RetryFields
        retries={p.maxRetries}
        delaySeconds={p.retryDelaySeconds}
        onRetries={p.onMaxRetries}
        onDelay={p.onRetryDelay}
      />

      <div className="summary">
        <RouteLabel from={p.from} to={p.to} />
        <dl className="kv">
          <div>
            <dt className="muted">Read</dt>
            <dd>
              <span className={behaviorTagClass(p.readStrategy)}>{behaviorName(p.readStrategy)}</span>
            </dd>
          </div>
          <div>
            <dt className="muted">Write</dt>
            <dd>
              <span className={behaviorTagClass(p.writeMode)}>{behaviorName(p.writeMode)}</span>
            </dd>
          </div>
          <div>
            <dt className="muted">Deletes</dt>
            <dd>
              <span className={behaviorTagClass(p.deleteStrategy)}>{behaviorName(p.deleteStrategy)}</span>
            </dd>
          </div>
          <div>
            <dt className="muted">Type changes</dt>
            <dd>
              <span className={behaviorTagClass(p.typeChange)}>{behaviorName(p.typeChange)}</span>
            </dd>
          </div>
          <div>
            <dt className="muted">Lineage columns</dt>
            <dd>
              {p.lineage.length > 0 ? <span className="mono">{lineageColumns(p.lineage)}</span> : 'None'}
            </dd>
          </div>
          {p.readStrategy === 'INCREMENTAL' && (
            <div>
              <dt className="muted">Rows per run</dt>
              <dd>{rowCapText(p.maxRowsPerRun)}</dd>
            </div>
          )}
          <div>
            <dt className="muted">Primary key</dt>
            <dd className="mono">{p.primaryKey.join(', ')}</dd>
          </div>
          {p.unverifiedKey && (
            <div>
              <dt className="muted">Key not verified</dt>
              <dd>{unverifiedReason(p.unverifiedKey)}: accepted by you</dd>
            </div>
          )}
          <div>
            <dt className="muted">Columns</dt>
            <dd className={p.copiedColumns ? 'mono' : undefined}>
              {p.copiedColumns ? p.copiedColumns.join(', ') : 'Every column, and any the source adds later'}
            </dd>
          </div>
          {p.readSettings && (
            <div>
              <dt className="muted">Read settings</dt>
              <dd>{p.readSettings}</dd>
            </div>
          )}
          {p.targetSettings.map((setting) => (
            <div key={setting.label}>
              <dt className="muted">{setting.label}</dt>
              <dd>{setting.value}</dd>
            </div>
          ))}
          <div>
            <dt className="muted">Schedule</dt>
            <dd>
              {scheduleText(
                p.scheduleType,
                buildScheduleConfig(p.scheduleType, {
                  intervalSeconds: p.intervalSeconds,
                  slaSeconds: p.slaSeconds,
                  minIntervalSeconds: p.minIntervalSeconds,
                  timed: p.timed,
                }),
                true,
              )}
            </dd>
          </div>
          <div>
            <dt className="muted">Time limit</dt>
            <dd>{runTimeoutText(p.runTimeoutSeconds, p.options.run_timeout_default_seconds)}</dd>
          </div>
          <div>
            <dt className="muted">Retries</dt>
            <dd>{retryText(p.maxRetries, p.retryDelaySeconds)}</dd>
          </div>
        </dl>
      </div>
      {/* Always here, empty until pre-flight answers: the answer arrives after the step opened,
          and a status that mounts with its text in it may not be announced. */}
      <p className={`preflight ${p.validation?.valid ? 'ok' : 'error'}`} role="status">
        {p.validation && (
          <>
            {p.validation.valid ? <CheckIcon /> : <CloseIcon />}
            <span>
              {p.validation.valid
                ? 'Pre-flight passed'
                : `Pre-flight failed: ${p.validation.errors.join('; ')}`}
            </span>
          </>
        )}
      </p>
      {p.validationWarning && <p className="muted small">{p.validationWarning}</p>}
      {p.validation?.data_loss && p.validation.data_loss.length > 0 && (
        <DataLossReview losses={p.validation.data_loss}>
          <label className="toggle-field">
            I accept this data loss. It is recorded with my name in the audit log.
            <span className="switch">
              <input
                type="checkbox"
                role="switch"
                aria-label="Accept the data loss"
                checked={p.lossAccepted}
                onChange={(e) => p.onLossAccepted(e.target.checked)}
              />
              <span className="track" aria-hidden>
                <span className="knob" />
              </span>
            </span>
          </label>
        </DataLossReview>
      )}
    </>
  )
}
