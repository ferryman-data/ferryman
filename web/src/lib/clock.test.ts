import { afterEach, describe, expect, it, vi } from 'vitest'

afterEach(() => {
  vi.doUnmock('./clock')
  vi.resetModules()
})

// The date helpers with the viewer's clock set, whatever the machine running the tests uses.
async function helpers(hour12: boolean) {
  vi.resetModules()
  vi.doMock('./clock', () => ({ VIEWER_CLOCK: { hour12 } }))
  const runs = await import('./runs')
  const charts = await import('./runCharts')
  return { ...runs, ...charts }
}

describe("times follow the viewer's own clock, in US English words", () => {
  const evening = '2026-10-11T21:40:39Z'
  const sameDay = [{ at: '2026-10-23T09:00:00Z' }, { at: '2026-10-23T15:30:00Z' }]

  it('shows a 24-hour reader no AM or PM, in a row, an exact time and a chart axis', async () => {
    const { shortWhen, exactWhen, axisTime } = await helpers(false)
    expect(shortWhen(evening)).toMatch(/^Oct \d{1,2}, \d{2}:\d{2}$/)
    expect(exactWhen(evening)).toMatch(/^Oct \d{1,2}, 2026, \d{2}:\d{2}:39 /)
    expect(axisTime(sameDay)(sameDay[1].at)).toMatch(/^\d{2}:\d{2}$/)
    for (const text of [shortWhen(evening), exactWhen(evening), axisTime(sameDay)(sameDay[1].at)])
      expect(text).not.toMatch(/AM|PM/)
  })

  it('shows a 12-hour reader AM or PM', async () => {
    const { shortWhen, exactWhen, axisTime } = await helpers(true)
    expect(shortWhen(evening)).toMatch(/^Oct \d{1,2}, \d{1,2}:\d{2} (AM|PM)$/)
    expect(exactWhen(evening)).toMatch(/^Oct \d{1,2}, 2026, \d{1,2}:\d{2}:39 (AM|PM) /)
    expect(axisTime(sameDay)(sameDay[1].at)).toMatch(/^\d{1,2}:\d{2} (AM|PM)$/)
  })
})
