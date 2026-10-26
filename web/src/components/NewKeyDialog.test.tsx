import { fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import NewKeyDialog from './NewKeyDialog'
import type { ApiKeyCreated } from '../api/client'

const created = { name: 'ci-deploy', token: 'drk_the-whole-secret-key' } as ApiKeyCreated

const clipboard = (writeText: () => Promise<void>) =>
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } })

describe('NewKeyDialog', () => {
  afterEach(() => vi.restoreAllMocks())

  // A toast renders under the dialog's backdrop, so the dialog says it itself.
  it('says in the dialog that the key was copied', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    clipboard(writeText)
    render(<NewKeyDialog created={created} onDone={() => {}} />)
    expect(screen.getByRole('status')).toBeEmptyDOMElement()
    fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Key copied to the clipboard.')
    expect(writeText).toHaveBeenCalledWith('drk_the-whole-secret-key')
  })

  it('says how to copy it by hand when the clipboard refuses', async () => {
    clipboard(vi.fn().mockRejectedValue(new Error('denied')))
    render(<NewKeyDialog created={created} onDone={() => {}} />)
    fireEvent.click(screen.getByRole('button', { name: 'Copy' }))
    expect(await screen.findByRole('status')).toHaveTextContent('Could not copy. Select the key and copy it.')
    expect(screen.getByRole('button', { name: 'Copy' })).toBeInTheDocument()
  })
})
