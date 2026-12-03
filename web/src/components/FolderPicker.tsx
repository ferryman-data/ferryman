import { errorMessage } from '../lib/errors'
import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { StreamFolders } from '../api/client'
import { useLatestRequest } from '../lib/latest'
import { FullText } from './Tooltip'
import { useAnchoredList } from './useAnchoredList'
import { isComposing } from '../lib/keys'
import { useLeave } from '../lib/useLeave'

interface Props {
  // The folder chosen: what was last picked, or typed and left.
  value: string
  onChange: (folder: string) => void
  // One level: the folders directly under `under` whose names start with `search`.
  load: (under: string, search: string) => Promise<StreamFolders>
  // Folders a pipeline already reads, by path, with that pipeline's name.
  taken: Record<string, { id: string; name: string }>
  placeholder?: string
  id?: string
}

interface Row {
  key: string
  label: string
  description?: string
  note?: string
  chosen?: boolean
  // Choosing it takes the folder, or opens its level ('' for the top).
  does: 'choose' | 'open'
  path: string
}

// Typing narrows an open level; a request per keystroke would be most of them wasted.
const TYPING_MS = 250

// A path as typed, less its outer slashes. Spaces stay: `sales ` and `sales` are two folders.
const trimmed = (path: string) => path.replace(/^\/+|\/+$/g, '')

// What a typed path asks for: the level it is in, and the start of a name in that level.
const split = (text: string) => {
  const path = text.replace(/^\/+/, '')
  const at = path.lastIndexOf('/')
  return { under: at < 0 ? '' : path.slice(0, at), search: path.slice(at + 1) }
}

// A folder chosen by typing its path, or by walking down from the top a level at a time, for a
// source with more folders than one list can hold. Nothing is asked of the source until the
// list is opened (the button, or ArrowDown): then it lists the level the typed path is in, and
// choosing a folder there opens that folder's level. What is typed is taken as it is, and the
// source says so when it then can't read it.
export default function FolderPicker({ value, onChange, load, taken, placeholder, id }: Props) {
  const listId = useId()
  const anchorRef = useRef<HTMLDivElement>(null)
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const timer = useRef<number | undefined>(undefined)
  const begin = useLatestRequest()

  const [text, setText] = useState(value)
  // The folder changed from outside (the source chosen again clears it): the field follows.
  const [shown, setShown] = useState(value)
  if (shown !== value) {
    setShown(value)
    setText(value)
  }
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState(-1)
  // null while a level is being read.
  const [level, setLevel] = useState<(StreamFolders & { under: string; search: string }) | null>(null)
  const [error, setError] = useState<string | null>(null)

  const close = useCallback(() => {
    window.clearTimeout(timer.current)
    begin()
    setOpen(false)
  }, [begin])
  // A picker that is gone asks for nothing more: an answer still on its way is not followed up.
  useEffect(
    () => () => {
      window.clearTimeout(timer.current)
      begin()
    },
    [begin],
  )

  const browse = (next: string, wait = 0) => {
    window.clearTimeout(timer.current)
    const isCurrent = begin()
    setOpen(true)
    setActive(-1)
    setLevel(null)
    setError(null)
    const { under, search } = split(next)
    const read = async () => {
      const found = await load(under, search)
      // The stream that reads everything (`*`) is no folder's name: opened on it, the list
      // shows the top, where it is chosen.
      if (isCurrent() && !under && search && found.whole === search)
        return { ...(await load('', '')), under, search: '' }
      return { ...found, under, search }
    }
    timer.current = window.setTimeout(() => {
      read()
        .then((found) => isCurrent() && setLevel(found))
        .catch((e) => isCurrent() && setError(errorMessage(e)))
    }, wait)
  }

  const choose = (folder: string) => {
    setText(folder)
    close()
    if (folder !== value) onChange(folder)
  }
  const take = (row: Row) => {
    if (row.does === 'choose') return choose(row.path)
    const next = row.path ? `${row.path}/` : ''
    setText(next)
    browse(next)
  }

  const rows: Row[] = []
  if (level) {
    const { under, search } = level
    const reader = (path: string) => (Object.hasOwn(taken, path) ? `Read by ${taken[path].name}` : undefined)
    if (under && !search) {
      rows.push({
        key: 'this',
        label: `Read ${under}`,
        description: level.table ? 'A Delta table' : 'This folder and every folder under it',
        note: reader(under),
        chosen: under === value,
        does: 'choose',
        path: under,
      })
      const above = under.includes('/') ? under.slice(0, under.lastIndexOf('/')) : ''
      rows.push({
        key: 'up',
        label: above ? `Back to ${above}` : 'Back to the top',
        does: 'open',
        path: above,
      })
    }
    const whole = level.whole
    if (whole && !search)
      rows.push({
        key: 'whole',
        label: whole,
        description: 'Everything here: the top and every folder',
        note: reader(whole),
        chosen: whole === value,
        does: 'choose',
        path: whole,
      })
    for (const folder of level.folders)
      rows.push({
        key: `f:${folder}`,
        label: `${folder.slice(folder.lastIndexOf('/') + 1)}/`,
        note: reader(folder),
        does: 'open',
        path: folder,
      })
  }

  const listStyle = useAnchoredList(open, anchorRef, listRef, rows.length + 1, close)
  useLeave(open, listRef)

  useEffect(() => {
    if (open && active >= 0)
      document.getElementById(`${listId}-opt-${active}`)?.scrollIntoView({ block: 'nearest' })
  }, [open, active, listId])

  const onKeyDown = (e: React.KeyboardEvent) => {
    // An input method's keys are its own: Enter confirms a candidate, the arrows move among them.
    if (isComposing(e)) return
    switch (e.key) {
      case 'ArrowDown':
        e.preventDefault()
        if (!open) browse(text)
        else setActive((i) => Math.min(i + 1, rows.length - 1))
        break
      case 'ArrowUp':
        if (!open) return
        e.preventDefault()
        setActive((i) => Math.max(i - 1, 0))
        break
      case 'Enter':
        // Never the form's submit: Enter takes the option, or the path as typed.
        e.preventDefault()
        if (open && rows[active]) take(rows[active])
        else choose(trimmed(text))
        break
      case 'Escape':
        if (!open) return
        // Closes the list only: inside a dialog, Escape reaching the document closed the dialog too.
        e.preventDefault()
        e.stopPropagation()
        close()
        break
    }
  }

  const where = level?.under || 'the top'
  return (
    <div className="folder-picker" ref={anchorRef}>
      <input
        ref={inputRef}
        id={id}
        role="combobox"
        aria-autocomplete="list"
        aria-expanded={open}
        aria-controls={open ? listId : undefined}
        aria-activedescendant={open && active >= 0 ? `${listId}-opt-${active}` : undefined}
        autoComplete="off"
        spellCheck={false}
        placeholder={placeholder}
        value={text}
        onChange={(e) => {
          setText(e.target.value)
          if (open) browse(e.target.value, TYPING_MS)
        }}
        onKeyDown={onKeyDown}
        onBlur={() => choose(trimmed(text))}
      />
      <button
        type="button"
        className="folder-browse"
        tabIndex={-1}
        aria-label="Browse folders"
        aria-expanded={open}
        onPointerDown={(e) => e.preventDefault()} // keep focus in the field
        onClick={() => {
          inputRef.current?.focus()
          if (open) close()
          else browse(text)
        }}
      >
        <svg className="select-chevron" viewBox="0 0 24 24" aria-hidden="true">
          <path d="M6 9.5 12 15.5 18 9.5" />
        </svg>
      </button>

      {open &&
        createPortal(
          <div
            ref={listRef}
            className="select-list folder-list"
            style={listStyle}
            onPointerDown={(e) => e.preventDefault()} // keep focus in the field
          >
            {!level && !error && (
              <p className="folder-status" role="status">
                <svg className="select-chevron spinner" viewBox="0 0 24 24" aria-hidden="true">
                  <circle cx="12" cy="12" r="8.5" strokeDasharray="40 18" />
                </svg>
                Loading folders…
              </p>
            )}
            {error && (
              <p className="folder-status error" role="alert">
                {error}
              </p>
            )}
            {level && level.folders.length === 0 && !level.table && (
              <p className="folder-status" role="status">
                {level.search
                  ? `No folder in ${where} starts with ${level.search}.`
                  : `No folders in ${where}.`}
              </p>
            )}
            <ul id={listId} role="listbox" aria-label="Folders">
              {rows.map((row, i) => (
                <FullText key={row.key} text={row.note ? `${row.label}: ${row.note}` : row.label}>
                  <li
                    id={`${listId}-opt-${i}`}
                    role="option"
                    aria-selected={Boolean(row.chosen)}
                    className={
                      'select-option' +
                      (i === active ? ' active' : '') +
                      (row.chosen ? ' selected' : '') +
                      (row.description ? ' described' : '')
                    }
                    onClick={() => take(row)}
                    onMouseEnter={() => setActive(i)}
                  >
                    {row.description ? (
                      <span className="select-text">
                        <span className="select-label">{row.label}</span>
                        <span className="select-desc">{row.description}</span>
                      </span>
                    ) : (
                      <span className="select-label">{row.label}</span>
                    )}
                    {row.note && <span className="select-note">{row.note}</span>}
                  </li>
                </FullText>
              ))}
            </ul>
            {level?.cut && (
              <p className="folder-status" role="status">
                More folders than one list shows. Type the start of a name to narrow it.
              </p>
            )}
          </div>,
          document.body,
        )}
    </div>
  )
}
