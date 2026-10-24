import type { Restart } from '../api/client'
import { shortWhen } from './runs'

// What the next run reads, said the same way in the notice and the dialog.
export function restartText(restart: Restart, readStrategy: string): string {
  if (restart.from === 'start')
    return readStrategy === 'CDC'
      ? 'The next run starts from the beginning: it snapshots the table again, then streams changes.'
      : 'The next run starts from the beginning: it reads the whole table.'
  const when = restart.completed_at ? ` (the run of ${shortWhen(restart.completed_at)})` : ''
  return `The next run reads past ${restart.cursor_column} ${restart.cursor_value}${when}.`
}

// Strategies with a position to restart from; FULL_LOAD reads everything every run.
export const canRestart = (readStrategy: string) => readStrategy === 'INCREMENTAL' || readStrategy === 'CDC'
