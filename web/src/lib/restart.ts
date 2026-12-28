import type { Restart } from '../api/client'
import { CHANGE_READS } from '../wizard/matrix'
import { shortWhen } from './runs'

const WHY = {
  connection: ', since its connection now points somewhere else',
  table: ', since a delete that did not finish may have dropped its destination table',
}

// What the next run reads, said the same way in the notice and the dialog.
export function restartText(restart: Restart, readStrategy: string): string {
  const why = restart.because ? WHY[restart.because] : ''
  if (restart.from === 'start')
    return CHANGE_READS.includes(readStrategy)
      ? `The next run starts from the beginning${why}: it snapshots the table again, then streams changes.`
      : `The next run starts from the beginning${why}: it reads the whole table.`
  const when = restart.completed_at ? ` (the run of ${shortWhen(restart.completed_at)})` : ''
  return `The next run reads past ${restart.cursor_column} ${watermarkLabel(String(restart.cursor_text ?? restart.cursor_value ?? ''))}${when}.`
}

// A watermark in the Restart dialog's list: as stored. Only text the page can't show as it is
// (empty, a control character, or white space other than single spaces between words) is quoted
// as JSON with every such character escaped, and so is text that starts with a quote, so that no
// two watermarks read the same.
export function watermarkLabel(text: string): string {
  // eslint-disable-next-line no-control-regex -- control characters are what is looked for
  if (/^(?!")\S+(?: \S+)*$/u.test(text) && !/[\u0000-\u001f\u007f-\u009f]/.test(text)) return text
  return JSON.stringify(text).replace(
    /[\s\u007f-\u009f]/gu,
    (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, '0')}`,
  )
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
