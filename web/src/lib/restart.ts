import type { Restart } from '../api/client'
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

// Strategies with a position to restart from; FULL_LOAD reads everything every run.
export const canRestart = (readStrategy: string) =>
  readStrategy === 'INCREMENTAL' || CHANGE_READS.includes(readStrategy)
