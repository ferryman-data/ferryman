import { expect } from 'vitest'

// At phone width a table.grid is a stack of cards and each cell names its column through
// data-label (index.css). The first cell is the card's title, and the actions and a .card-hide
// cell, which a card leaves out, need no label.
export function expectCardLabels(table: HTMLTableElement) {
  const headers = [...table.querySelectorAll('thead th')].map((th) => th.textContent?.trim() ?? '')
  const rows = [...table.querySelectorAll('tbody tr')].filter((tr) => tr.children.length === headers.length)
  expect(rows.length).toBeGreaterThan(0)
  for (const tr of rows) {
    const cells = [...tr.children] as HTMLElement[]
    cells.forEach((td, i) => {
      if (i === 0 || td.classList.contains('actions-cell') || td.classList.contains('card-hide'))
        expect(td.dataset.label).toBeUndefined()
      else expect(td.dataset.label).toBe(headers[i])
    })
  }
}
