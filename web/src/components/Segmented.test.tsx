import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import Segmented from './Segmented'

const units = [
  { value: 'minutes', label: 'minutes' },
  { value: 'hours', label: 'hours' },
]

describe('Segmented', () => {
  it('is a radio group named on its own, with the chosen one checked and raised', () => {
    render(<Segmented name="u" ariaLabel="Unit" value="hours" options={units} onChange={() => {}} />)
    expect(screen.getByRole('radiogroup', { name: 'Unit' })).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'hours' })).toBeChecked()
    expect(screen.getByRole('radio', { name: 'hours' }).closest('label')).toHaveClass('on')
    expect(screen.getByRole('radio', { name: 'minutes' }).closest('label')).not.toHaveClass('on')
  })

  it('says which was chosen', () => {
    const onChange = vi.fn()
    render(<Segmented name="u" ariaLabel="Unit" value="minutes" options={units} onChange={onChange} />)
    fireEvent.click(screen.getByRole('radio', { name: 'hours' }))
    expect(onChange).toHaveBeenCalledWith('hours')
  })

  it('leaves the naming to a fieldset when it has no name of its own', () => {
    render(<Segmented name="u" value="minutes" options={units} onChange={() => {}} />)
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })
})
