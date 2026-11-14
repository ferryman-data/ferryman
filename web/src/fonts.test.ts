import { describe, expect, it } from 'vitest'
import html from '../index.html?raw'
import monoLicense from '../node_modules/@fontsource/ibm-plex-mono/LICENSE?raw'
import sansLicense from '../node_modules/@fontsource/ibm-plex-sans/LICENSE?raw'
import monoServed from '../public/licenses/IBM-Plex-Mono-OFL.txt?raw'
import sansServed from '../public/licenses/IBM-Plex-Sans-OFL.txt?raw'
import main from './main.tsx?raw'

describe('the fonts ship with the app (#316)', () => {
  it('asks no other host for a font or a stylesheet', () => {
    expect(html).not.toMatch(/fonts\.googleapis\.com|fonts\.gstatic\.com/)
    expect(html).not.toMatch(/<link[^>]+rel="stylesheet"/)
  })

  it('imports the five weights the design system uses, and no other', () => {
    const imports = [...main.matchAll(/import '@fontsource\/([^']+)'/g)].map((m) => m[1])
    expect(imports).toEqual([
      'ibm-plex-sans/400.css',
      'ibm-plex-sans/500.css',
      'ibm-plex-sans/600.css',
      'ibm-plex-mono/400.css',
      'ibm-plex-mono/500.css',
    ])
  })

  it('serves each family s license as its package has it', () => {
    // The Open Font License asks that it travel with the fonts: an upgrade that changes a
    // package's copy fails here until the served one follows.
    expect(sansServed).toBe(sansLicense)
    expect(monoServed).toBe(monoLicense)
  })
})
