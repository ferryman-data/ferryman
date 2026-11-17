import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import BusyLabel from './BusyLabel'

describe('BusyLabel', () => {
  it('says what the button does, or the spinner and what it is doing while busy', () => {
    const { rerender, container } = render(
      <button>
        <BusyLabel busy={false} doing="Saving…">
          Save role
        </BusyLabel>
      </button>,
    )
    expect(screen.getByRole('button', { name: 'Save role' })).toBeInTheDocument()
    expect(container.querySelector('.spinner')).toBeNull()
    rerender(
      <button>
        <BusyLabel busy doing="Saving…">
          Save role
        </BusyLabel>
      </button>,
    )
    expect(screen.getByRole('button', { name: 'Saving…' })).toBeInTheDocument()
    expect(container.querySelector('.spinner')).not.toBeNull()
  })
})
