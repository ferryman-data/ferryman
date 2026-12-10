import { describe, expect, it } from 'vitest'
import { DEFAULT_RUN_WINDOW, RUN_WINDOWS, runWindow, windowWords } from './runCounts'

describe('runWindow', () => {
  it('is a window the API takes, else the default', () => {
    for (const w of RUN_WINDOWS) expect(runWindow(w.value)).toBe(w.value)
    for (const text of ['', '7d', '4H', '__proto__']) expect(runWindow(text)).toBe(DEFAULT_RUN_WINDOW)
  })
  // The API's RUN_WINDOWS (api/runs.py): the three windows, four hours the default.
  it('offers the windows the API counts', () => {
    expect(RUN_WINDOWS.map((w) => w.value)).toEqual(['1h', '4h', '24h'])
    expect(DEFAULT_RUN_WINDOW).toBe('4h')
  })
})

describe('windowWords', () => {
  it('finishes "in …" for each window', () => {
    expect(RUN_WINDOWS.map((w) => windowWords(w.value))).toEqual([
      'the last hour',
      'the last 4 hours',
      'the last 24 hours',
    ])
  })
})
