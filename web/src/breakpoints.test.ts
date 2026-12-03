import { describe, expect, it } from 'vitest'
import html from '../index.html?raw'
import layout from './components/Layout.tsx?raw'
import css from './index.css?raw'
import catalog from './pages/Catalog.tsx?raw'
import dataFlow from './pages/DataFlow.tsx?raw'
import pipelines from './pages/Pipelines.tsx?raw'

// A media query a component asks `matchMedia` for must be one the stylesheet has, written the
// same way: the two "must agree", and a comment on each side was the only thing saying so (#323).
// The component tests mock `matchMedia`, so they can't see a mismatch.
const queryOf = (source: string, name: string) => {
  const found = new RegExp(`const ${name} = '([^']+)'`).exec(source)
  if (!found) throw new Error(`${name} is not a string constant any more`)
  return found[1]
}

describe('breakpoints agree between the components and the stylesheet', () => {
  it.each([
    ['DRAWER_QUERY', layout],
    ['NARROW_QUERY', catalog],
    ['PHONE_QUERY', dataFlow],
    ['HIDDEN_HEADINGS_QUERY', pipelines],
  ])('%s is a media query of index.css', (name, source) => {
    expect(css).toContain(`@media ${queryOf(source, name)} {`)
  })

  // The rail is the class Layout sets, so the stylesheet has no block of its own for RAIL_QUERY;
  // what it keeps is the content padding up to the rail's end, which the rail's table fit counts on.
  it('RAIL_QUERY ends where the stylesheet s rail padding does', () => {
    expect(queryOf(layout, 'RAIL_QUERY')).toMatch(/width < 1280px\)$/)
    expect(css).toContain('@media (width < 1280px) {')
  })

  it('has its forced-colors and print blocks (#319)', () => {
    expect(css).toContain('@media (forced-colors: active) {')
    expect(css).toContain('@media print {')
  })

  it('colors the browser s own bar as the top bar, a card of the theme it loads in', () => {
    // The first --surface is the dark theme's, the one a page with no choice loads in;
    // theme.ts:showTheme sets it again for the theme shown.
    const surface = /--surface: (#[0-9a-f]{6});/.exec(css)![1]
    expect(html).toContain(`<meta name="theme-color" content="${surface}" />`)
  })
})

describe("a connection's check list", () => {
  // `.check` is also the Key and Copy cells of the column table: unscoped, the list's flex rule
  // took them out of the table's layout (Copilot's third review of #485).
  it('styles its rows only inside the list', () => {
    const selectors = [...css.matchAll(/^([^\n{}@/][^{}]*)\{/gm)].flatMap((m) =>
      m[1].split(',').map((s) => s.trim()),
    )
    const loose = selectors.filter((s) => /^\.check(?![-\w])/.test(s))
    expect(loose).toEqual([])
    expect(selectors).toContain('.check-list > .check')
  })
})

describe('a failure said inside a list card', () => {
  // The catalog's pane puts a table's load error straight in the card, where it sat against the
  // card's edge (seen on 0.35.0).
  it('is inset as the card’s help line is', () => {
    const rule = /\.list-card > \.error \{([^}]*)\}/.exec(css)?.[1] ?? ''
    const help = /\.list-card > \.list-help \{([^}]*)\}/.exec(css)?.[1] ?? ''
    const padding = /padding: ([^;]+);/.exec(help)?.[1]
    expect(padding).toBeTruthy()
    expect(rule).toContain(`padding: ${padding};`)
  })
})
