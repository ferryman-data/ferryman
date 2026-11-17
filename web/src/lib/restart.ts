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

// A watermark in the Restart dialog's list: as stored. Only text that would show as nothing, or
// lose spaces the page collapses, is quoted as JSON with its spaces kept, so it can be told apart.
export function watermarkLabel(text: string): string {
  if (text !== '' && text === text.trim() && !/\s{2,}/.test(text)) return text
  return JSON.stringify(text).replaceAll(' ', '\u00a0')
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
