import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import Select, { type SelectOption } from './Select'

const options: SelectOption[] = [
  { value: 'a', label: 'Alpha' },
  { value: 'b', label: 'Bravo' },
  { value: 'c', label: 'Charlie' },
]

function setup(over: Partial<React.ComponentProps<typeof Select>> = {}) {
  const onChange = vi.fn()
  render(
    <Select
      value="a"
      options={options}
      onChange={onChange}
      ariaLabel="Letter"
      {...over}
    />,
  )
  const trigger = screen.getByRole('combobox', { name: 'Letter' })
  return { onChange, trigger }
}

const activeLabel = (trigger: HTMLElement) => {
  const id = trigger.getAttribute('aria-activedescendant')
  return id ? document.getElementById(id)?.textContent : null
}

describe('Select', () => {
  it('shows the selected label and stays closed initially', () => {
    const { trigger } = setup()
    expect(trigger.textContent).toContain('Alpha')
    expect(trigger.getAttribute('aria-expanded')).toBe('false')
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('shows the placeholder when nothing is selected', () => {
    const { trigger } = setup({ value: '', placeholder: 'Select a letter…' })
    expect(trigger.textContent).toContain('Select a letter…')
  })

  it('opens on click and on ArrowDown', () => {
    const { trigger } = setup()
    fireEvent.click(trigger)
    expect(screen.getByRole('listbox')).toBeTruthy()
    expect(trigger.getAttribute('aria-expanded')).toBe('true')

    fireEvent.keyDown(trigger, { key: 'Escape' })
    expect(screen.queryByRole('listbox')).toBeNull()

    fireEvent.keyDown(trigger, { key: 'ArrowDown' })
    expect(screen.getByRole('listbox')).toBeTruthy()
  })

  it('moves the active option with arrows and Home/End', () => {
    const { trigger } = setup()
    fireEvent.click(trigger)
    expect(activeLabel(trigger)).toBe('Alpha')

    fireEvent.keyDown(trigger, { key: 'ArrowDown' })
    expect(activeLabel(trigger)).toBe('Bravo')

    fireEvent.keyDown(trigger, { key: 'End' })
    expect(activeLabel(trigger)).toBe('Charlie')

    fireEvent.keyDown(trigger, { key: 'Home' })
    expect(activeLabel(trigger)).toBe('Alpha')

    // does not wrap past the last option
    fireEvent.keyDown(trigger, { key: 'ArrowUp' })
    expect(activeLabel(trigger)).toBe('Alpha')
  })

  it('selects the active option with Enter and closes', () => {
    const { trigger, onChange } = setup()
    fireEvent.click(trigger)
    fireEvent.keyDown(trigger, { key: 'ArrowDown' })
    fireEvent.keyDown(trigger, { key: 'Enter' })

    expect(onChange).toHaveBeenCalledWith('b')
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('selects on option click', () => {
    const { trigger, onChange } = setup()
    fireEvent.click(trigger)
    fireEvent.click(screen.getByRole('option', { name: 'Charlie' }))
    expect(onChange).toHaveBeenCalledWith('c')
  })

  it('Escape closes without selecting and returns focus to the trigger', () => {
    const { trigger, onChange } = setup()
    fireEvent.click(trigger)
    fireEvent.keyDown(trigger, { key: 'ArrowDown' })
    fireEvent.keyDown(trigger, { key: 'Escape' })

    expect(onChange).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(trigger)
  })

  it('jumps to a prefix match when typing', () => {
    const { trigger } = setup()
    fireEvent.click(trigger)
    fireEvent.keyDown(trigger, { key: 'c' })
    expect(activeLabel(trigger)).toBe('Charlie')
  })

  it('closes on an outside pointerdown', () => {
    const { trigger } = setup()
    fireEvent.click(trigger)
    expect(screen.getByRole('listbox')).toBeTruthy()

    fireEvent.pointerDown(document.body)
    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('marks the selected option and does not open when disabled', () => {
    const { trigger } = setup({ value: 'b', disabled: true })
    fireEvent.click(trigger)
    expect(screen.queryByRole('listbox')).toBeNull()
    expect(trigger.hasAttribute('disabled')).toBe(true)
  })
})

describe('Select scrolling', () => {
  const many: SelectOption[] = Array.from({ length: 30 }, (_, i) => ({
    value: `v${i}`,
    label: `Option ${i}`,
  }))

  it('stays open when the option list itself is scrolled', () => {
    const onChange = vi.fn()
    render(<Select value="v0" options={many} onChange={onChange} ariaLabel="Many" />)
    const trigger = screen.getByRole('combobox', { name: 'Many' })
    fireEvent.click(trigger)

    const list = screen.getByRole('listbox')
    fireEvent.scroll(list)

    expect(screen.queryByRole('listbox')).toBeTruthy()
  })

  it('still closes when the page behind it scrolls', () => {
    render(<Select value="v0" options={many} onChange={vi.fn()} ariaLabel="Many" />)
    fireEvent.click(screen.getByRole('combobox', { name: 'Many' }))
    expect(screen.getByRole('listbox')).toBeTruthy()

    fireEvent.scroll(document)

    expect(screen.queryByRole('listbox')).toBeNull()
  })

  it('keeps the list open while arrowing to the end of a long list', () => {
    render(<Select value="v0" options={many} onChange={vi.fn()} ariaLabel="Many" />)
    const trigger = screen.getByRole('combobox', { name: 'Many' })
    fireEvent.click(trigger)

    // scrollIntoView scrolls the list, which must not dismiss it
    fireEvent.keyDown(trigger, { key: 'End' })

    expect(screen.queryByRole('listbox')).toBeTruthy()
    const id = trigger.getAttribute('aria-activedescendant')
    expect(document.getElementById(id!)?.textContent).toBe('Option 29')
  })
})
