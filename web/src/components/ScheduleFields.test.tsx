import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ScheduleFields, { RetryFields, RunTimeoutField } from './ScheduleFields'
import type { CatalogOptions } from '../api/client'

const options = {
  schedule_types: [
    { value: 'FIXED_INTERVAL', description: 'every N seconds' },
    { value: 'SLA_DRIVEN', description: 'keep data fresh' },
    { value: 'MANUAL', description: 'on demand' },
  ],
} as CatalogOptions

function setup(over: Partial<Parameters<typeof ScheduleFields>[0]> = {}) {
  const props = {
    options,
    scheduleType: 'FIXED_INTERVAL',
    intervalSeconds: 900,
    slaSeconds: 3600,
    minIntervalSeconds: 60,
    timed: { times: ['02:00'], timeZone: 'UTC', days: ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] },
    onTimed: vi.fn(),
    onScheduleType: vi.fn(),
    onInterval: vi.fn(),
    onSla: vi.fn(),
    onMinInterval: vi.fn(),
    ...over,
  }
  render(<ScheduleFields {...props} />)
  return props
}

// The custom box shows once Custom is chosen, or when the stored value is no preset.
function customBox(scope: Pick<typeof screen, 'queryByRole' | 'getByLabelText'> = screen) {
  const chip = scope.queryByRole('button', { name: 'Custom…' })
  if (chip) fireEvent.click(chip)
  return scope.getByLabelText('Custom')
}

describe('ScheduleFields', () => {
  it('offers MANUAL, and shows it as the current schedule of a manual pipeline', () => {
    // L-24: MANUAL was filtered out and could be chosen nowhere, so editing a manual
    // pipeline showed no schedule selected at all.
    setup({ scheduleType: 'MANUAL' })
    // In words, as the lists and a pipeline's page say them; never the enum's name.
    expect(screen.getByText('Fixed interval')).toBeInTheDocument()
    expect(screen.getByText('Freshness SLA')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: /^Manual/ })).toBeChecked()
    expect(screen.queryByText('MANUAL')).toBeNull()
    expect(screen.queryByText('Run every')).toBeNull()
  })

  it('gives the custom field a real placeholder', () => {
    // UX-27: it showed "—", which the form-layouts spec replaced with real placeholders.
    setup()
    expect(customBox()).toHaveAttribute('placeholder', 'e.g. 45')
  })

  it('shows a stored interval that is not a preset as the custom value', () => {
    // L-24: 7200 s matched no preset and the custom field started empty, so the current
    // schedule was invisible.
    setup({ intervalSeconds: 7200 })
    expect(customBox()).toHaveValue(2)
    expect(screen.getByRole('radio', { name: 'hours' })).toBeChecked()
    // The chosen chip is Custom, and no preset.
    expect(document.querySelector('.preset.on')).toHaveTextContent('Custom')
  })

  it('shows a non-preset interval in minutes when it is not whole hours', () => {
    setup({ intervalSeconds: 5400 })
    expect(customBox()).toHaveValue(90)
    expect(screen.getByRole('radio', { name: 'minutes' })).toBeChecked()
  })

  it('reports a schedule type change', () => {
    const p = setup()
    fireEvent.click(screen.getByText('Freshness SLA'))
    expect(p.onScheduleType).toHaveBeenCalledWith('SLA_DRIVEN')
  })

  it('shows one duration field for a fixed interval', () => {
    setup()
    expect(screen.getByText('Run every')).toBeInTheDocument()
    expect(screen.queryByText('Data no staler than')).toBeNull()
  })

  it('shows both the target and the floor for SLA_DRIVEN', () => {
    setup({ scheduleType: 'SLA_DRIVEN' })
    expect(screen.getByText('Data no staler than')).toBeInTheDocument()
    expect(screen.getByText('But no more often than every')).toBeInTheDocument()
    expect(screen.queryByText('Run every')).toBeNull()
  })

  it('reports the seconds behind a preset', () => {
    const p = setup()
    fireEvent.click(screen.getByText('6h'))
    expect(p.onInterval).toHaveBeenCalledWith(21600)
  })

  it('marks the preset matching the current value', () => {
    setup({ intervalSeconds: 3600 })
    expect(screen.getByText('1h').className).toContain('on')
    expect(screen.getByText('15m').className).not.toContain('on')
  })

  it('says which preset is chosen without relying on its color', () => {
    // #318: the chosen preset differed by color alone, and a screen reader heard no difference.
    setup({ intervalSeconds: 3600 })
    const chosen = screen.getByRole('button', { name: '1h', pressed: true })
    expect(chosen.querySelector('svg')).not.toBeNull()
    const other = screen.getByRole('button', { name: '15m', pressed: false })
    expect(other.querySelector('svg')).toBeNull()
  })

  it('converts a custom value using the selected unit', async () => {
    const p = setup()
    fireEvent.change(customBox(), { target: { value: '45' } })
    expect(p.onInterval).toHaveBeenLastCalledWith(45 * 60)

    expect(screen.getByRole('radiogroup', { name: 'Unit' })).toBeInTheDocument()
    fireEvent.click(screen.getByRole('radio', { name: 'hours' }))
    expect(p.onInterval).toHaveBeenLastCalledWith(45 * 3600)
  })

  it('ignores a custom value that is empty or not a positive number', () => {
    const p = setup()
    fireEvent.change(customBox(), { target: { value: '' } })
    fireEvent.change(customBox(), { target: { value: '-5' } })
    expect(p.onInterval).not.toHaveBeenCalled()
  })

  it('tells the form of a custom value it does not apply, and says so once the box is left', () => {
    const onInvalid = vi.fn()
    setup({ onInvalid, intervalSeconds: 2700 })
    const box = customBox() as HTMLInputElement
    expect(onInvalid).toHaveBeenLastCalledWith('Run every', false)
    // Emptied, no preset holds the 45 minutes that would still be saved.
    fireEvent.change(box, { target: { value: '' } })
    expect(onInvalid).toHaveBeenLastCalledWith('Run every', true)
    expect(screen.queryByRole('alert')).toBeNull()
    fireEvent.blur(box)
    expect(screen.getByRole('alert')).toHaveTextContent("A number above 0; this value isn't applied.")
    expect(box).toBeInvalid()
    fireEvent.click(screen.getByRole('button', { name: '1h' }))
    expect(onInvalid).toHaveBeenLastCalledWith('Run every', false)
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('refuses text the browser cannot read, though the box was empty and still reads as empty', () => {
    const onInvalid = vi.fn()
    setup({ onInvalid })
    const box = customBox() as HTMLInputElement
    expect(onInvalid).toHaveBeenLastCalledWith('Run every', false)
    Object.defineProperty(box, 'validity', { value: { badInput: true }, configurable: true })
    fireEvent.input(box)
    expect(onInvalid).toHaveBeenLastCalledWith('Run every', true)
  })

  it('keeps the custom box and its unit away until Custom is chosen, and the preset until a value is typed', () => {
    // Three of these on a screen showed nine controls for three values.
    setup({ intervalSeconds: 900 })
    expect(screen.queryByLabelText('Custom')).toBeNull()
    expect(screen.queryByRole('radiogroup', { name: 'Unit' })).toBeNull()
    const chip = screen.getByRole('button', { name: 'Custom…' })
    expect(chip).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(chip)
    expect(chip).toHaveAttribute('aria-expanded', 'true')
    expect(screen.getByLabelText('Custom')).toHaveFocus()
    expect(screen.getByText('15m').className).toContain('on')
    // A preset puts the box away again.
    fireEvent.click(screen.getByText('30m'))
    expect(screen.queryByLabelText('Custom')).toBeNull()
  })

  it('drops the preset highlight once a custom value is typed', () => {
    setup({ intervalSeconds: 900 })
    expect(screen.getByText('15m').className).toContain('on')
    fireEvent.change(customBox(), { target: { value: '15' } })
    expect(screen.getByText('15m').className).not.toContain('on')
  })
})

describe('RunTimeoutField', () => {
  const opts = { run_timeout_default_seconds: 86400 } as CatalogOptions
  function limit(seconds: number | null) {
    const onChange = vi.fn()
    render(<RunTimeoutField options={opts} seconds={seconds} onChange={onChange} />)
    return onChange
  }

  it("offers the deployment's default first, named by its length, and marks it when unset", () => {
    limit(null)
    const chips = screen.getAllByRole('button').map((b) => b.textContent)
    expect(chips).toEqual(['Default (24h)', '1h', '6h', '12h', '2d', 'Custom…'])
    expect(screen.getByText('Default (24h)').className).toContain('on')
  })

  it('reports a preset as seconds and the default as null', () => {
    const onChange = limit(21600)
    expect(screen.getByText('6h').className).toContain('on')
    expect(screen.getByText('Default (24h)').className).not.toContain('on')
    fireEvent.click(screen.getByText('12h'))
    expect(onChange).toHaveBeenLastCalledWith(43200)
    fireEvent.click(screen.getByText('Default (24h)'))
    expect(onChange).toHaveBeenLastCalledWith(null)
  })

  it('shows a stored limit that is no preset as the custom value', () => {
    limit(5400)
    expect(customBox()).toHaveValue(90)
    expect(document.querySelector('.preset.on')).toHaveTextContent('Custom')
  })

  it('refuses a custom limit past 30 days and says so instead of sending it', () => {
    // The API refuses more than 30 days; the old value would have been saved without a word.
    const onChange = limit(null)
    fireEvent.change(customBox(), { target: { value: '43201' } })
    expect(onChange).not.toHaveBeenCalled()
    expect(screen.getByRole('alert')).toHaveTextContent("At most 30d; this value isn't applied.")
    fireEvent.change(customBox(), { target: { value: '43200' } })
    expect(onChange).toHaveBeenLastCalledWith(30 * 86400)
    expect(screen.queryByRole('alert')).toBeNull()
  })
})

describe('RetryFields', () => {
  function retries(over: Partial<Parameters<typeof RetryFields>[0]> = {}) {
    const props = { retries: 3, delaySeconds: 60, onRetries: vi.fn(), onDelay: vi.fn(), ...over }
    render(<RetryFields {...props} />)
    return props
  }

  it('says how often a failed run is retried, and after how long', () => {
    retries()
    expect(screen.getByLabelText('Retries after a failure')).toHaveAccessibleDescription(
      '3 times, after 1m, 2m and 4m: each wait is twice the one before.',
    )
  })

  it('applies a count from 0 to 10 and refuses anything else on blur', () => {
    const p = retries()
    const input = screen.getByLabelText('Retries after a failure')
    fireEvent.change(input, { target: { value: '5' } })
    expect(p.onRetries).toHaveBeenLastCalledWith(5)
    fireEvent.change(input, { target: { value: '11' } })
    fireEvent.blur(input)
    expect(p.onRetries).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('alert')).toHaveTextContent('A whole number from 0 to 10')
  })

  it('tells the form of a count it does not apply', () => {
    const onInvalid = vi.fn()
    retries({ onInvalid })
    const input = screen.getByLabelText('Retries after a failure')
    fireEvent.change(input, { target: { value: '11' } })
    expect(onInvalid).toHaveBeenLastCalledWith('Retries after a failure', true)
    fireEvent.change(input, { target: { value: '2' } })
    expect(onInvalid).toHaveBeenLastCalledWith('Retries after a failure', false)
  })

  it('asks for no delay when there are no retries', () => {
    retries({ retries: 0 })
    expect(screen.queryByRole('group', { name: 'First retry after' })).toBeNull()
    expect(screen.getByText('A failed run fails for good at once.')).toBeInTheDocument()
  })

  it('reports a delay choice', () => {
    const p = retries()
    fireEvent.click(screen.getByRole('button', { name: '5m' }))
    expect(p.onDelay).toHaveBeenLastCalledWith(300)
  })

  it('takes a delay under a minute, which the server allows', () => {
    const p = retries()
    const delay = within(screen.getByRole('group', { name: 'First retry after' }))
    fireEvent.change(customBox(delay), { target: { value: '0.5' } })
    expect(p.onDelay).toHaveBeenLastCalledWith(30)
  })

  it('says why a last wait over a day is refused', () => {
    retries({ retries: 10, delaySeconds: 600 })
    expect(screen.getByRole('alert')).toHaveTextContent('The last retry would wait 85h 20m')
  })
})

describe('a TIME_OF_DAY schedule', () => {
  const timed = { times: ['02:00', '14:30'], timeZone: 'America/Chicago', days: ['mon', 'tue'] }
  const shown = (over = {}) => setup({ scheduleType: 'TIME_OF_DAY', timed: { ...timed, ...over } })

  it('shows its times, days and zone only once it is chosen', () => {
    setup()
    expect(screen.queryByRole('group', { name: /Run at/ })).toBeNull()
  })

  it('shows each time in a box of its own, and the days ticked', () => {
    shown()
    expect(screen.getByLabelText('Time 1')).toHaveValue('02:00')
    expect(screen.getByLabelText('Time 2')).toHaveValue('14:30')
    expect(screen.getByRole('checkbox', { name: 'Mon' })).toBeChecked()
    expect(screen.getByRole('checkbox', { name: 'Wed' })).not.toBeChecked()
    expect(screen.getByRole('combobox', { name: /Time zone/ })).toHaveTextContent('America/Chicago')
  })

  it('reports a changed, an added and a removed time', () => {
    const p = shown()
    fireEvent.change(screen.getByLabelText('Time 2'), { target: { value: '15:00' } })
    expect(p.onTimed).toHaveBeenLastCalledWith({ ...timed, times: ['02:00', '15:00'] })
    fireEvent.click(screen.getByRole('button', { name: 'Add time' }))
    expect(p.onTimed).toHaveBeenLastCalledWith({ ...timed, times: ['02:00', '14:30', ''] })
    fireEvent.click(screen.getByRole('button', { name: 'Remove time 1, 02:00' }))
    expect(p.onTimed).toHaveBeenLastCalledWith({ ...timed, times: ['14:30'] })
  })

  it('never offers to remove the only time', () => {
    shown({ times: ['02:00'] })
    expect(screen.queryByRole('button', { name: /Remove time/ })).toBeNull()
  })

  it('offers no more times once it has the most the API takes', () => {
    shown({ times: Array.from({ length: 24 }, (_, hour) => `${String(hour).padStart(2, '0')}:00`) })
    expect(screen.queryByRole('button', { name: 'Add time' })).toBeNull()
  })

  it('reports a day ticked and unticked', () => {
    const p = shown()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Wed' }))
    expect(p.onTimed).toHaveBeenLastCalledWith({ ...timed, days: ['mon', 'tue', 'wed'] })
    fireEvent.click(screen.getByRole('checkbox', { name: 'Mon' }))
    expect(p.onTimed).toHaveBeenLastCalledWith({ ...timed, days: ['tue'] })
  })
})
