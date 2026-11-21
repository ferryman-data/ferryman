import { describe, expect, it } from 'vitest'
import html from '../index.html?raw'
import monoLicense from '../node_modules/@fontsource/geist-mono/LICENSE?raw'
import sansLicense from '../node_modules/@fontsource/inter/LICENSE?raw'
import monoServed from '../public/licenses/Geist-Mono-OFL.txt?raw'
import sansServed from '../public/licenses/Inter-OFL.txt?raw'
import main from './main.tsx?raw'
import viteConfig from '../vite.config.ts?raw'

describe('the fonts ship with the app (#316)', () => {
  it('asks no other host for a font or a stylesheet', () => {
    expect(html).not.toMatch(/fonts\.googleapis\.com|fonts\.gstatic\.com/)
    expect(html).not.toMatch(/<link[^>]+rel="stylesheet"/)
  })

  it('builds every font as a file, never inlined', () => {
    // The content security policy's font-src is 'self': a small subset inlined as a data: URI
    // is refused, and the page draws in a fallback font.
    expect(viteConfig).toMatch(/assetsInlineLimit: 0,/)
  })

  it('imports the five weights the design system uses, and no other', () => {
    const imports = [...main.matchAll(/import '@fontsource\/([^']+)'/g)].map((m) => m[1])
    expect(imports).toEqual([
      'inter/400.css',
      'inter/500.css',
      'inter/600.css',
      'geist-mono/400.css',
      'geist-mono/500.css',
    ])
  })

  it('serves each family s license as its package has it', () => {
    // The Open Font License asks that it travel with the fonts: an upgrade that changes a
    // package's copy fails here until the served one follows.
    expect(sansServed).toBe(sansLicense)
    expect(monoServed).toBe(monoLicense)
  })
})
