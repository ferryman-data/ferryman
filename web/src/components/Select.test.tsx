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
  render(<Select value="a" options={options} onChange={onChange} ariaLabel="Letter" {...over} />)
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

  // jsdom lays nothing out, so the trigger's place is stubbed.
  const at = (el: HTMLElement, top: number) => {
    el.getBoundingClientRect = () =>
      ({ top, left: 40, bottom: top + 32, right: 240, width: 200, height: 32 }) as DOMRect
  }

  it('still closes when the page behind it scrolls', () => {
    render(<Select value="v0" options={many} onChange={vi.fn()} ariaLabel="Many" />)
    const trigger = screen.getByRole('combobox', { name: 'Many' })
    at(trigger, 300)
    fireEvent.click(trigger)
    expect(screen.getByRole('listbox')).toBeTruthy()

    at(trigger, 260)
    fireEvent.scroll(document)

    expect(screen.queryByRole('listbox')).toBeNull()
  })

  // A click on a trigger out of view scrolls it in first, and that scroll's event arrives a frame
  // later, after the list opened: it closed the list at once.
  it('stays open for a scroll that left the trigger where it was', () => {
    render(<Select value="v0" options={many} onChange={vi.fn()} ariaLabel="Many" />)
    const trigger = screen.getByRole('combobox', { name: 'Many' })
    at(trigger, 300)
    fireEvent.click(trigger)

    fireEvent.scroll(document)

    expect(screen.queryByRole('listbox')).toBeTruthy()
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

describe('Select disabled options', () => {
  const withDisabled: SelectOption[] = [
    { value: 'a', label: 'Alpha' },
    { value: 'b', label: 'Bravo', disabled: true, note: 'Pipeline already configured: p1' },
    { value: 'c', label: 'Charlie' },
  ]

  const open = (trigger: HTMLElement) => fireEvent.click(trigger)
  const option = (label: string) =>
    [...document.querySelectorAll<HTMLElement>('[role=option]')].find((o) =>
      o.textContent?.startsWith(label),
    ) as HTMLElement

  it('marks the option disabled and shows why next to it', () => {
    const { trigger } = setup({ options: withDisabled })
    open(trigger)

    expect(option('Bravo').getAttribute('aria-disabled')).toBe('true')
    expect(option('Bravo').textContent).toContain('Pipeline already configured: p1')
    expect(option('Alpha').getAttribute('aria-disabled')).toBeNull()
  })

  it('does not pick a disabled option, and stays open', () => {
    const { trigger, onChange } = setup({ options: withDisabled })
    open(trigger)

    fireEvent.click(option('Bravo'))

    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByRole('listbox')).toBeTruthy()
  })

  it('arrows past a disabled option', () => {
    const { trigger } = setup({ options: withDisabled })
    open(trigger)
    expect(activeLabel(trigger)).toContain('Alpha')

    fireEvent.keyDown(trigger, { key: 'ArrowDown' })

    expect(activeLabel(trigger)).toContain('Charlie')
    fireEvent.keyDown(trigger, { key: 'ArrowUp' })
    expect(activeLabel(trigger)).toContain('Alpha')
  })

  it('does not pick a disabled option from the keyboard either', () => {
    const { trigger, onChange } = setup({ options: [{ ...withDisabled[1] }, withDisabled[2]], value: '' })
    open(trigger)

    fireEvent.keyDown(trigger, { key: 'Enter' })

    expect(onChange).toHaveBeenCalledWith('c')
  })

  it('does not land typeahead on a disabled option', () => {
    const { trigger } = setup({ options: withDisabled })
    open(trigger)

    fireEvent.keyDown(trigger, { key: 'b' })

    expect(activeLabel(trigger)).not.toContain('Bravo')
  })

  it('keeps the label and the note apart, so a long label can shrink without hiding the note', () => {
    const { trigger } = setup({
      options: [
        {
          value: 'a',
          label: 'a_very_long_table_name'.repeat(5),
          disabled: true,
          note: 'Pipeline already configured: p1',
        },
        { value: 'b', label: 'Bravo' },
      ],
      value: 'b',
    })
    open(trigger)

    const first = document.querySelector('[role=option]') as HTMLElement
    expect(first.querySelector('.select-label')?.textContent).toBe('a_very_long_table_name'.repeat(5))
    expect(first.querySelector('.select-note')?.textContent).toBe('Pipeline already configured: p1')
  })

  it('shows the whole label and note on hover when either is cut short, with no title', () => {
    const { trigger } = setup({
      options: [{ value: 'a', label: 'Alpha', disabled: true, note: 'Pipeline already configured: p1' }],
      value: '',
    })
    open(trigger)

    const option = document.querySelector('[role=option]') as HTMLElement
    expect(option).not.toHaveAttribute('title')
    const label = option.querySelector('.select-label') as HTMLElement
    Object.defineProperty(label, 'scrollWidth', { configurable: true, value: 300 })
    Object.defineProperty(label, 'clientWidth', { configurable: true, value: 100 })
    fireEvent.mouseEnter(option)
    expect(document.body.querySelector('.tip-bubble')).toHaveTextContent(
      'Alpha: Pipeline already configured: p1',
    )
  })

  it('shows what an option means as a second line', () => {
    const { trigger } = setup({
      options: [{ value: 'FAILED', label: 'Failed', description: 'Failed; will be retried.' }],
      value: '',
    })
    open(trigger)
    const option = screen.getByRole('option', { name: /Failed/ })
    expect(option.querySelector('.select-desc')).toHaveTextContent('Failed; will be retried.')
    expect(option).toHaveClass('described')
  })

  it('says its choices are loading in place of a value, and cannot be opened until they arrive', () => {
    const { trigger } = setup({ options: [], value: '', loading: 'Loading tables…' })
    expect(trigger).toHaveTextContent('Loading tables…')
    expect(trigger).toBeDisabled()
    expect(trigger).toHaveAttribute('aria-busy', 'true')
    expect(trigger.querySelector('.spinner')).toBeInTheDocument()
    open(trigger)
    expect(document.querySelector('[role=option]')).toBeNull()
  })
})
