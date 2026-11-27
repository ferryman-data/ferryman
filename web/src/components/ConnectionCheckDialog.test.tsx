import { StrictMode } from 'react'
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import ConnectionCheckDialog from './ConnectionCheckDialog'
import type { ConnectionCheckResult } from '../api/client'

const passed = (role: 'source' | 'destination', check: string) => ({
  role,
  check,
  outcome: 'passed' as const,
  detail: null,
  fix: null,
})

const ok: ConnectionCheckResult = {
  ok: true,
  checks: [passed('source', 'Connects'), passed('source', 'May use schema src')],
}

const failed: ConnectionCheckResult = {
  ok: false,
  checks: [
    passed('source', 'Connects'),
    {
      role: 'source',
      check: 'May use schema src',
      outcome: 'failed',
      detail: 'app has no USAGE on schema src.',
      fix: 'GRANT USAGE ON SCHEMA "src" TO "app";',
    },
  ],
}

function open(over: Partial<React.ComponentProps<typeof ConnectionCheckDialog>> = {}) {
  const props = {
    title: 'Check connection',
    confirmLabel: 'Create connection',
    check: vi.fn().mockResolvedValue(ok),
    onSave: vi.fn().mockResolvedValue(undefined),
    onCancel: vi.fn(),
    ...over,
  }
  render(<ConnectionCheckDialog {...props} />)
  return props
}

describe('ConnectionCheckDialog', () => {
  it('says it is checking, then lists each check and how it came out', async () => {
    let answer!: (r: ConnectionCheckResult) => void
    const check = vi.fn(() => new Promise<ConnectionCheckResult>((resolve) => (answer = resolve)))
    open({ check, autoSave: false })

    const dialog = screen.getByRole('dialog', { name: 'Check connection' })
    expect(within(dialog).getByRole('status')).toHaveTextContent('Checking the connection…')
    expect(within(dialog).getByRole('button', { name: 'Create connection' })).toBeDisabled()

    answer(ok)
    const list = await within(dialog).findByRole('list', { name: 'Checks' })
    const items = within(list).getAllByRole('listitem')
    expect(items).toHaveLength(2)
    expect(items[0]).toHaveTextContent('As a source')
    expect(items[0]).toHaveTextContent('Connects')
    expect(items[0]).toHaveTextContent('Passed')
    expect(items[1]).toHaveTextContent('May use schema src')
  })

  it('saves at once when every check passed', async () => {
    const props = open()
    await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1))
  })

  it('stays open once saved, with the checks that passed, until it is closed', async () => {
    // It closed the moment the save returned, so the checks were never read (the maintainer,
    // 2026-11-23).
    const props = open({ onSaved: vi.fn() })
    const dialog = await screen.findByRole('dialog', { name: 'Connection saved' })
    expect(screen.getByRole('status')).toHaveTextContent('Every check passed. The connection is saved.')
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    // Nothing left to do but close it: no second save, no check again, no way back to the form.
    expect(screen.queryByRole('button', { name: 'Create connection' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Check again' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull()
    expect(props.onSaved).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Close' }))

    expect(props.onSaved).toHaveBeenCalledTimes(1)
    expect(props.onCancel).not.toHaveBeenCalled()
    expect(props.onSave).toHaveBeenCalledTimes(1)
    expect(dialog).toBeInTheDocument()
  })

  it('waits for the button on a warning, said in its own words, and saves when pressed', async () => {
    // A right only some pipelines need (#489's review): not a failure, and not "not checked".
    const props = open({
      onSaved: vi.fn(),
      check: vi.fn().mockResolvedValue({
        ok: true,
        checks: [
          passed('destination', 'Connects'),
          {
            ...passed('destination', 'May update and delete rows in schema dst'),
            outcome: 'warning',
            detail: 'loader has no DELETE on schema dst.',
            fix: 'GRANT DELETE ON SCHEMA::[dst] TO [loader];',
          },
        ],
      }),
    })
    const button = await screen.findByRole('button', { name: 'Create connection' })
    await waitFor(() => expect(button).toBeEnabled())
    expect(props.onSave).not.toHaveBeenCalled()
    expect(screen.getByRole('status')).toHaveTextContent('Nothing failed. Read the warning before you save.')
    const row = screen.getAllByRole('listitem')[1]
    expect(row).toHaveTextContent('Warning')
    expect(row).toHaveTextContent('loader has no DELETE on schema dst.')
    expect(row).toHaveTextContent('GRANT DELETE ON SCHEMA::[dst] TO [loader];')
    expect(row).toHaveClass('warning')

    fireEvent.click(button)
    await screen.findByRole('dialog', { name: 'Connection saved' })
    expect(screen.getByRole('status')).toHaveTextContent('The connection is saved, with a warning.')
  })

  it('speaks of no save for a warning in Test, which saves nothing', async () => {
    // Test on the list has no Save button, and the connection is saved already (Copilot's review
    // of #490).
    open({
      readOnly: true,
      onSave: undefined,
      check: vi.fn().mockResolvedValue({
        ok: true,
        checks: [
          {
            ...passed('destination', 'May update and delete rows'),
            outcome: 'warning',
            detail: 'No DELETE.',
          },
        ],
      }),
    })
    await screen.findByRole('listitem')
    expect(screen.getByRole('status')).toHaveTextContent(/^Nothing failed\. There is a warning\.$/)
  })

  it('says saved after the button too, and what could not be checked', async () => {
    const props = open({
      onSaved: vi.fn(),
      check: vi.fn().mockResolvedValue({
        ok: true,
        checks: [{ ...passed('source', 'Connects'), outcome: 'not_checked', detail: 'Could not ask.' }],
      }),
    })
    fireEvent.click(await screen.findByRole('button', { name: 'Create connection' }))
    const dialog = await screen.findByRole('dialog', { name: 'Connection saved' })
    expect(screen.getByRole('status')).toHaveTextContent(
      'The connection is saved. Some of it could not be checked.',
    )
    // The dialog listens for Escape from the effect that gives it the focus: a key sent before
    // that effect ran is heard by nothing.
    await waitFor(() => expect(dialog).toHaveFocus())
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(props.onSaved).toHaveBeenCalledTimes(1))
  })

  it('keeps the focus inside the dialog when the button that saved is gone', async () => {
    // The pressed button is removed by the saved state: left as it was, the focus fell to the
    // page and Tab reached the form behind the dialog (Copilot's review of #487).
    open({ onSaved: vi.fn(), warning: <p>Restarts orders.</p> })
    const button = await screen.findByRole('button', { name: 'Create connection' })
    await waitFor(() => expect(button).toBeEnabled())
    button.focus()
    fireEvent.click(button)

    const dialog = await screen.findByRole('dialog', { name: 'Connection saved' })
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true))
    // And Tab stays in it: its one control takes it back.
    fireEvent.keyDown(document.activeElement!, { key: 'Tab' })
    expect(dialog.contains(document.activeElement)).toBe(true)
  })

  it('shows no saved state for a save that was refused', async () => {
    open({ onSaved: vi.fn(), onSave: vi.fn().mockRejectedValue(new Error('Name taken')) })
    expect(await screen.findByRole('alert')).toHaveTextContent('Name taken')
    expect(screen.queryByRole('dialog', { name: 'Connection saved' })).toBeNull()
  })

  it('waits for the button when told not to save by itself', async () => {
    const props = open({ autoSave: false })
    const save = await screen.findByRole('button', { name: 'Create connection' })
    await waitFor(() => expect(save).toBeEnabled())
    expect(props.onSave).not.toHaveBeenCalled()

    fireEvent.click(save)
    await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1))
  })

  it('waits for the button when something could not be checked, saying what', async () => {
    const check = vi.fn().mockResolvedValue({
      ok: true,
      checks: [
        passed('destination', 'Connects'),
        {
          role: 'destination',
          check: 'May write to the container',
          outcome: 'not_checked',
          detail: "Storage can't be asked whether a credential may write without writing.",
          fix: null,
        },
      ],
    })
    const props = open({ check })

    const item = (await screen.findByText('May write to the container')).closest('li')!
    expect(item).toHaveTextContent('Not checked')
    expect(item).toHaveTextContent("Storage can't be asked whether a credential may write without writing.")
    expect(props.onSave).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Create connection' }))
    await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1))
  })

  it('offers no save for a check that failed, and shows why and the fix', async () => {
    const props = open({ check: vi.fn().mockResolvedValue(failed) })

    const item = (await screen.findByText('May use schema src')).closest('li')!
    expect(item).toHaveTextContent('Failed')
    expect(item).toHaveTextContent('app has no USAGE on schema src.')
    expect(within(item).getByText('GRANT USAGE ON SCHEMA "src" TO "app";').tagName).toBe('CODE')
    const save = screen.getByRole('button', { name: 'Create connection' })
    expect(save).toBeDisabled()
    expect(save).toHaveAccessibleDescription(
      'Nothing is saved until every check passes. Correct it, then check again.',
    )
    fireEvent.click(save)
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('checks again when asked, and saves once that passes', async () => {
    const check = vi.fn().mockResolvedValueOnce(failed).mockResolvedValueOnce(ok)
    const props = open({ check })
    await screen.findByText('app has no USAGE on schema src.')

    fireEvent.click(screen.getByRole('button', { name: 'Check again' }))

    await waitFor(() => expect(check).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(props.onSave).toHaveBeenCalledTimes(1))
  })

  it('goes back to the form on Cancel, having saved nothing', async () => {
    const props = open({ check: vi.fn().mockResolvedValue(failed) })
    await screen.findByText('app has no USAGE on schema src.')

    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }))

    expect(props.onCancel).toHaveBeenCalledTimes(1)
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('says so when the check itself could not be asked for, and lets it be tried again', async () => {
    const check = vi
      .fn()
      .mockRejectedValueOnce(new Error('Too many connection checks: try again in 12 seconds.'))
    check.mockResolvedValueOnce(ok)
    const props = open({ check, autoSave: false })

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Too many connection checks: try again in 12 seconds.',
    )
    expect(screen.getByRole('button', { name: 'Create connection' })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }))
    await screen.findByText('May use schema src')
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('keeps the dialog open with the server’s words when the save is refused', async () => {
    const onSave = vi.fn().mockRejectedValue(new Error('A connection named prod-pg already exists'))
    open({ onSave })

    expect(await screen.findByRole('alert')).toHaveTextContent('A connection named prod-pg already exists')
    expect(screen.getByRole('dialog')).toBeInTheDocument()
  })

  it('shows a warning it was given under the checks, and then always waits for the button', async () => {
    const props = open({
      title: 'Restart pipelines',
      confirmLabel: 'Save and restart',
      warning: <p>These pipelines will read everything again: orders</p>,
    })

    expect(await screen.findByText(/These pipelines will read everything again: orders/)).toBeInTheDocument()
    const save = screen.getByRole('button', { name: 'Save and restart' })
    await waitFor(() => expect(save).toBeEnabled())
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('only shows the checks when it is read-only, with a Close', async () => {
    const props = open({ title: 'prod-pg', readOnly: true })

    await screen.findByText('May use schema src')
    expect(screen.getByRole('button', { name: 'Close' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Create connection' })).toBeNull()
    expect(props.onSave).not.toHaveBeenCalled()
  })

  it('saves once under StrictMode, which runs its effects twice', async () => {
    const props = {
      title: 'Check connection',
      confirmLabel: 'Create connection',
      check: vi.fn().mockResolvedValue(ok),
      onSave: vi.fn().mockResolvedValue(undefined),
      onCancel: vi.fn(),
    }
    render(
      <StrictMode>
        <ConnectionCheckDialog {...props} />
      </StrictMode>,
    )
    await waitFor(() => expect(props.onSave).toHaveBeenCalled())
    await new Promise((r) => setTimeout(r, 20))
    expect(props.onSave).toHaveBeenCalledTimes(1)
  })

  it('groups the checks of a connection that is both by role', async () => {
    const check = vi.fn().mockResolvedValue({
      ok: true,
      checks: [passed('source', 'Connects'), passed('destination', 'Connects')],
    })
    open({ check, autoSave: false })

    const items = within(await screen.findByRole('list', { name: 'Checks' })).getAllByRole('listitem')
    expect(items[0]).toHaveTextContent('As a source')
    expect(items[1]).toHaveTextContent('As a destination')
  })
})
