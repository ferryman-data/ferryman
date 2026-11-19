import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import type { StreamFolders } from '../api/client'
import FolderPicker from './FolderPicker'

const LEVELS: Record<string, string[]> = {
  '': ['logs', 'sales'],
  sales: ['sales/2025', 'sales/2026'],
  'sales/2026': [],
}

const level = (under: string, search: string, over: Partial<StreamFolders> = {}): StreamFolders => ({
  folders: (LEVELS[under] ?? []).filter((f) => f.slice(f.lastIndexOf('/') + 1).startsWith(search)),
  table: false,
  whole: under ? null : '*',
  cut: false,
  pipelines: {},
  ...over,
})

function setup(over: Partial<React.ComponentProps<typeof FolderPicker>> = {}) {
  const onChange = vi.fn()
  const load = vi.fn(async (under: string, search: string) => level(under, search))
  render(
    <label>
      Folder
      <FolderPicker value="" onChange={onChange} load={load} taken={{}} {...over} />
    </label>,
  )
  const field = screen.getByRole('combobox', { name: 'Folder' }) as HTMLInputElement
  return { onChange, load: (over.load as typeof load) ?? load, field }
}

const optionNames = () => screen.getAllByRole('option').map((o) => o.textContent)
const option = (name: string) => screen.getAllByRole('option').find((o) => o.textContent?.startsWith(name))!

describe('FolderPicker', () => {
  it('asks the source for nothing until the list is opened', () => {
    const { load, field, onChange } = setup()
    fireEvent.change(field, { target: { value: 'sales/2026' } })
    expect(load).not.toHaveBeenCalled()
    expect(screen.queryByRole('listbox')).toBeNull()

    // What was typed is the folder, as it is, once the field is left.
    fireEvent.blur(field)
    expect(onChange).toHaveBeenCalledWith('sales/2026')
    expect(load).not.toHaveBeenCalled()
  })

  it('lists the top when opened, then each folder chosen, one level a request', async () => {
    const { load, field, onChange } = setup()
    fireEvent.click(screen.getByRole('button', { name: 'Browse folders' }))
    expect(screen.getByText('Loading folders…')).toBeInTheDocument()
    await waitFor(() =>
      expect(optionNames()).toEqual(['*Everything here: the top and every folder', 'logs/', 'sales/']),
    )
    expect(load.mock.calls).toEqual([['', '']])
    expect(field.getAttribute('aria-expanded')).toBe('true')

    fireEvent.click(option('sales/'))
    await waitFor(() => expect(optionNames().slice(2)).toEqual(['2025/', '2026/']))
    expect(field.value).toBe('sales/')
    expect(load.mock.calls.at(-1)).toEqual(['sales', ''])
    // Opening a folder chooses nothing yet.
    expect(onChange).not.toHaveBeenCalled()

    fireEvent.click(option('2026/'))
    expect(await screen.findByText('No folders in sales/2026.')).toBeInTheDocument()
    fireEvent.click(option('Read sales/2026'))
    expect(onChange).toHaveBeenCalledWith('sales/2026')
    expect(field.value).toBe('sales/2026')
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(load).toHaveBeenCalledTimes(3)
  })

  it('opens at the level of the path already typed, narrowed by the name begun', async () => {
    const { load, field } = setup()
    fireEvent.change(field, { target: { value: 'sales/20' } })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await waitFor(() => expect(optionNames()).toEqual(['2025/', '2026/']))
    expect(load.mock.calls).toEqual([['sales', '20']])
  })

  it('narrows an open level as the name is typed, after a pause', async () => {
    vi.useFakeTimers()
    try {
      const { load, field } = setup()
      fireEvent.keyDown(field, { key: 'ArrowDown' })
      await act(() => vi.advanceTimersByTimeAsync(0))
      fireEvent.change(field, { target: { value: 's' } })
      fireEvent.change(field, { target: { value: 'sa' } })
      expect(load).toHaveBeenCalledTimes(1)
      await act(() => vi.advanceTimersByTimeAsync(250))
      expect(load.mock.calls).toEqual([
        ['', ''],
        ['', 'sa'],
      ])
      expect(optionNames()).toEqual(['sales/'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps the spaces of a typed folder name, which Storage tells apart', () => {
    const { field, onChange } = setup()
    fireEvent.change(field, { target: { value: '/sales /' } })
    fireEvent.blur(field)
    expect(onChange).toHaveBeenCalledWith('sales ')
  })

  it('opens at the top when everything is what was chosen', async () => {
    const { load, field } = setup({ value: '*' })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await waitFor(() => expect(optionNames()).toContain('sales/'))
    expect(screen.getByRole('option', { name: /^\*/, selected: true })).toBeInTheDocument()
    expect(load.mock.calls).toEqual([
      ['', '*'],
      ['', ''],
    ])
  })

  it('asks nothing more of the source once it is closed or gone', async () => {
    // Its `load` is the wizard's, which a later request of another source must not be cut by.
    let answer: (v: StreamFolders) => void = () => {}
    const load = vi.fn(() => new Promise<StreamFolders>((resolve) => (answer = resolve)))
    const { field } = setup({ load, value: '*' })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(field, { key: 'Escape' })
    await act(async () => answer(level('', '*')))
    expect(load).toHaveBeenCalledTimes(1)

    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2))
    cleanup()
    await act(async () => answer(level('', '*')))
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('follows a folder cleared from outside', () => {
    const props = { onChange: vi.fn(), load: vi.fn(), taken: {} }
    const { rerender } = render(<FolderPicker value="sales/2026" {...props} />)
    expect((screen.getByRole('combobox') as HTMLInputElement).value).toBe('sales/2026')
    rerender(<FolderPicker value="" {...props} />)
    expect((screen.getByRole('combobox') as HTMLInputElement).value).toBe('')
  })

  it('goes back up a level', async () => {
    const { field } = setup({ value: 'sales/2026' })
    fireEvent.change(field, { target: { value: 'sales/' } })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    fireEvent.click(await screen.findByRole('option', { name: 'Back to the top' }))
    await waitFor(() => expect(optionNames()).toContain('logs/'))
    expect(field.value).toBe('')
  })

  it('is worked from the keyboard, and Enter never submits the form around it', async () => {
    const onSubmit = vi.fn((e: React.FormEvent) => e.preventDefault())
    const onChange = vi.fn()
    render(
      <form onSubmit={onSubmit}>
        <FolderPicker value="" onChange={onChange} load={async (u, s) => level(u, s)} taken={{}} />
      </form>,
    )
    const field = screen.getByRole('combobox') as HTMLInputElement
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await screen.findByRole('option', { name: 'sales/' })
    expect(field.getAttribute('aria-activedescendant')).toBeNull()
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    expect(document.getElementById(field.getAttribute('aria-activedescendant')!)?.textContent).toBe('logs/')
    fireEvent.keyDown(field, { key: 'Enter' })
    await screen.findByRole('option', { name: /^Read logs/ })
    expect(field.value).toBe('logs/')

    fireEvent.keyDown(field, { key: 'Escape' })
    expect(screen.queryByRole('listbox')).toBeNull()
    // With the list closed, Enter takes the path as typed, without its slashes.
    fireEvent.keyDown(field, { key: 'Enter' })
    expect(onChange).toHaveBeenCalledWith('logs')
    expect(onSubmit).not.toHaveBeenCalled()
  })

  // An input method's keys are its own: Enter confirms a candidate and the arrows move among them.
  it('leaves keys that belong to an input method alone', async () => {
    const onChange = vi.fn()
    const load = vi.fn(async (u: string, se: string) => level(u, se))
    render(<FolderPicker value="" onChange={onChange} load={load} taken={{}} />)
    const field = screen.getByRole('combobox') as HTMLInputElement
    fireEvent.change(field, { target: { value: '売上' } })
    fireEvent.keyDown(field, { key: 'ArrowDown', isComposing: true })
    fireEvent.keyDown(field, { key: 'Enter', isComposing: true })
    fireEvent.keyDown(field, { key: 'Enter', keyCode: 229 })
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(load).not.toHaveBeenCalled()
    expect(onChange).not.toHaveBeenCalledWith('売上')
  })

  it('says which pipeline already reads a folder, and that a Delta table is one', async () => {
    const load = vi.fn(async (under: string, search: string) =>
      level(under, search, under === 'sales' ? { folders: [], table: true } : {}),
    )
    const { field } = setup({ load, taken: { sales: { id: 'p1', name: 'nightly' } } })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    expect((await screen.findByRole('option', { name: /^sales\// })).textContent).toBe(
      'sales/Read by nightly',
    )
    fireEvent.click(option('sales/'))
    const table = await screen.findByRole('option', { name: /^Read sales/ })
    expect(table.textContent).toBe('Read salesA Delta tableRead by nightly')
    expect(screen.queryByText(/No folders/)).toBeNull()
  })

  it('says when a level has more folders than it lists, and why one could not be read', async () => {
    const load = vi
      .fn<(under: string, search: string) => Promise<StreamFolders>>()
      .mockResolvedValueOnce(level('', '', { cut: true }))
      .mockRejectedValueOnce(new Error('Could not list folders: 403'))
    const { field } = setup({ load })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    expect(await screen.findByText(/More folders than one list shows/)).toBeInTheDocument()
    fireEvent.click(option('sales/'))
    expect((await screen.findByRole('alert')).textContent).toContain('Could not list folders: 403')
  })

  it('shows only the answer to the latest request', async () => {
    const answers: Record<string, (v: StreamFolders) => void> = {}
    const load = vi.fn((under: string) => new Promise<StreamFolders>((resolve) => (answers[under] = resolve)))
    const { field } = setup({ load })
    fireEvent.change(field, { target: { value: 'sales/' } })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await waitFor(() => expect(load).toHaveBeenCalledTimes(1))
    fireEvent.keyDown(field, { key: 'Escape' })
    fireEvent.change(field, { target: { value: '' } })
    fireEvent.keyDown(field, { key: 'ArrowDown' })
    await waitFor(() => expect(load).toHaveBeenCalledTimes(2))
    await act(async () => answers['']?.(level('', '')))
    await act(async () => answers['sales']?.(level('sales', '')))
    expect(optionNames()).toContain('logs/')
    expect(optionNames()).not.toContain('2025/')
  })
})
