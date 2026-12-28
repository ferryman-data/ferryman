import { behaviorName } from '../lib/behaviorTags'
import { useEffect } from 'react'
import type { CatalogOptions, ConnectorCatalogEntry } from '../api/client'
import { CHANGE_READ_NEEDS_KEY } from '../lib/key'
import { CHANGE_READS, deleteStrategyInvalidReason, noDeletesReason, writeModeInvalidReason } from './matrix'

// Which read strategies, write modes and delete handlings a pipeline is offered, and why not,
// for the wizard of one table and the wizard of several.

// What one table rules out though its source supports it.
export interface TableLimits {
  // No change feed to read (a folder that isn't a Delta table).
  noCdc: boolean
  // No column the source can follow (a Delta table with no column that orders).
  noIncremental: boolean
  // The key is one the source can't prove unique (lib/key.ts), which no change read takes.
  unverifiedKey: boolean
}

// Why Rows per run isn't offered for a source (the catalog's row_cap, the engine's
// row_cap_problem), or undefined when it is: pre-flight refuses a cap on such a source.
export function noRowCapOf(source: ConnectorCatalogEntry | undefined): string | undefined {
  return source?.row_cap === false
    ? `Rows per run is not offered here: ${source.display_name} can't stop a read at a number of rows.`
    : undefined
}

export function readReasonOf(supported: string[], limits: TableLimits, strategy: string): string | null {
  if (!supported.includes(strategy)) return `source doesn't support ${behaviorName(strategy)}`
  if (strategy === 'CDC' && limits.noCdc) return 'this table has no change feed to read'
  if (CHANGE_READS.includes(strategy) && limits.unverifiedKey) return CHANGE_READ_NEEDS_KEY
  return strategy === 'INCREMENTAL' && limits.noIncremental ? "this table can't be read incrementally" : null
}

export function writeReasonOf(
  dest: ConnectorCatalogEntry | undefined,
  options: CatalogOptions | null,
  readStrategy: string,
  mode: string,
): string | null {
  if (dest && !dest.supported_write_modes?.includes(mode))
    return `destination doesn't support ${behaviorName(mode)}`
  return options ? writeModeInvalidReason(mode, readStrategy, options.constraints) : null
}

export function deleteReasonOf(
  dest: ConnectorCatalogEntry | undefined,
  options: CatalogOptions | null,
  readStrategy: string,
  writeMode: string,
  strategy: string,
  source: ConnectorCatalogEntry | undefined,
): string | null {
  if (dest && !dest.supported_delete_strategies?.includes(strategy))
    return `destination doesn't support ${behaviorName(strategy)}`
  const noDeletes = noDeletesReason(strategy, readStrategy, source)
  if (noDeletes) return noDeletes
  return options ? deleteStrategyInvalidReason(strategy, readStrategy, writeMode, options.constraints) : null
}

// The forms only offer valid options, so a selection can be left pointing at one that has since
// disappeared: this moves it to something still on offer.
export function useBehaviorCorrection(a: {
  options: CatalogOptions | null
  supportedRead: string[]
  limits: TableLimits
  dest: ConnectorCatalogEntry | undefined
  source: ConnectorCatalogEntry | undefined
  destConnId: string
  readStrategy: string
  writeMode: string
  deleteStrategy: string
  onRead: (v: string) => void
  onWrite: (v: string) => void
  onDelete: (v: string) => void
}): void {
  const { options, supportedRead, dest, source, destConnId, readStrategy, writeMode, deleteStrategy } = a
  const { noCdc, noIncremental, unverifiedKey } = a.limits
  const { onRead, onWrite, onDelete } = a

  // writeMode is a dependency because delete handling narrows on it, so changing the write mode
  // can retire the selected delete strategy.
  useEffect(() => {
    if (!options) return
    if (writeReasonOf(dest, options, readStrategy, writeMode)) {
      const ok = options.write_modes.find((m) => !writeReasonOf(dest, options, readStrategy, m.value))
      // Deliberate: the correction depends on options that arrive asynchronously, so it
      // can't live only in the change handlers (see "Wizard and forms" in web/CLAUDE.md).
      if (ok) onWrite(ok.value)
    }
    if (deleteReasonOf(dest, options, readStrategy, writeMode, deleteStrategy, source)) {
      const ok = options.delete_strategies.find(
        (d) => !deleteReasonOf(dest, options, readStrategy, writeMode, d.value, source),
      )
      if (ok) onDelete(ok.value)
    }
    // dest, not just destConnId: the connector only exists once the catalog has loaded, which
    // can be after the options, and the correction must run again then; the source's too. The setters are the
    // caller's and change nothing about when a correction is due.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readStrategy, destConnId, dest, source, writeMode, options])

  // A source chosen while the catalog is loaded moves the read strategy in its handler; a draft
  // restored before it arrives has no such moment, and would stay on a strategy the source
  // rejects. The table's schema, which says whether it can be read incrementally, arrives the
  // same way.
  useEffect(() => {
    const offered = supportedRead.filter(
      (rs) =>
        (rs !== 'INCREMENTAL' || !noIncremental) &&
        (rs !== 'CDC' || !noCdc) &&
        !(unverifiedKey && CHANGE_READS.includes(rs)),
    )
    // Deliberate, like the effect above: it depends on data that arrives asynchronously.
    if (offered.length > 0 && !offered.includes(readStrategy)) onRead(offered[0])
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [supportedRead, readStrategy, noIncremental, noCdc, unverifiedKey])
}

// Why the steps drawn from the catalog's options can't go on without them; `failed` is the load's
// own error, which the page shows above.
export const optionsMissing = (failed: string | null | undefined): string =>
  failed ? 'The choices for this step could not be loaded: reload the page.' : 'Loading the choices…'
