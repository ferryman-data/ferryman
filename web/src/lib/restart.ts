import type { Restart, RestartPoint } from '../api/client'
import { CHANGE_READS } from '../wizard/matrix'
import { shortWhen } from './runs'

// What the next run reads, said the same way in the notice and the dialog.
export function restartText(restart: Restart, readStrategy: string): string {
  const why = restart.because === 'connection' ? ', since its connection now points somewhere else' : ''
  if (restart.from === 'start')
    return CHANGE_READS.includes(readStrategy)
      ? `The next run starts from the beginning${why}: it snapshots the table again, then streams changes.`
      : `The next run starts from the beginning${why}: it reads the whole table.`
  const when = restart.completed_at ? ` (the run of ${shortWhen(restart.completed_at)})` : ''
  return `The next run reads past ${restart.cursor_column} ${restart.cursor_value}${when}.`
}

// A past watermark in the Restart dialog's list: when a run reached it, the watermark, and how
// many runs since left it there, so a run that isn't listed is accounted for.
export function restartPointLabel(point: RestartPoint): string {
  const later =
    point.later_runs > 0
      ? ` · unchanged by ${point.later_runs} later ${point.later_runs === 1 ? 'run' : 'runs'}`
      : ''
  return `${shortWhen(point.completed_at)} · ${String(point.cursor_value)}${later}`
}

// What a restart from the beginning reads, and deletes, said the same way in the Restart dialog and
// the edit form's offer.
export function fromBeginningText(readStrategy: string, deleteStrategy: string): string {
  return CHANGE_READS.includes(readStrategy)
    ? 'Takes a new snapshot of the table, then streams changes.' +
        (deleteStrategy === 'HARD_DELETE'
          ? ' Rows the source no longer has are deleted from the destination.'
          : '')
    : 'Reads the whole table again.'
}

// Strategies with a position to restart from; FULL_LOAD reads everything every run.
export const canRestart = (readStrategy: string) =>
  readStrategy === 'INCREMENTAL' || CHANGE_READS.includes(readStrategy)
