import stylelint from 'stylelint'
import { describe, expect, it } from 'vitest'
import config from '../.stylelintrc.json'

// What Stylelint refuses, by rule name, for a rule body.
async function refused(declarations: string): Promise<string[]> {
  const { results } = await stylelint.lint({ code: `.x {\n  ${declarations}\n}\n`, config })
  return results[0].warnings.map((w) => w.rule)
}

describe('Stylelint enforces what web/CLAUDE.md says it does (#321)', () => {
  it.each([
    ['a color literal', 'color: #fff;'],
    ['a named color', 'color: red;'],
    ['a color function', 'color: rgb(0 0 0);'],
    ['the color() function', 'color: color(display-p3 1 0 0);'],
    ['light-dark()', 'color: light-dark(var(--text), var(--bg));'],
    ['a length on padding', 'padding: 4px;'],
    ['a viewport unit on margin', 'margin-top: 2vw;'],
    ['a character unit on padding', 'padding-inline-start: 2ch;'],
    // Review of #362: a list of refused units always misses one; no unit is allowed at all.
    ['a dynamic viewport unit on padding', 'padding: 2dvh;'],
    ['a logical viewport unit on margin', 'margin-inline: 2vi;'],
    ['a container unit on a gap', 'gap: 2cqi;'],
    ['a viewport unit on font-size', 'font-size: 2svh;'],
    ['a viewport unit on a radius', 'border-radius: 1lvw;'],
    ['a percentage on a gap', 'gap: 5%;'],
    ['the old spelling of gap', 'grid-gap: 8px;'],
    ['a length on font-size', 'font-size: 13px;'],
    ['a percentage on line-height', 'line-height: 120%;'],
    ['a length on a radius', 'border-radius: 4px;'],
    ['a length on a logical radius', 'border-start-start-radius: 4px;'],
    ['a weight that is not a token', 'font-weight: 700;'],
    ['a family that is not a token', 'font-family: Arial;'],
    ['the font shorthand', 'font: 700 13px/1.2 Arial;'],
    ['outline: none', 'outline: none;'],
    ['outline: 0', 'outline: 0;'],
    ['outline: 0 none', 'outline: 0 none;'],
    ['a zero outline width', 'outline-width: 0;'],
    ['a zero outline width with a unit', 'outline-width: 0rem;'],
    ['a zero outline in another spelling', 'outline: 0.0px solid var(--accent);'],
    ['a zero outline with no leading digit', 'outline: .0em solid var(--accent);'],
    ['a transparent outline', 'outline-color: transparent;'],
    ['a transparent outline, in the shorthand', 'outline: 2px solid transparent;'],
    ['a disable with no reason', '/* stylelint-disable-next-line color-no-hex */\n  color: #fff;'],
    [
      'a disable that disables nothing',
      '/* stylelint-disable-next-line color-no-hex -- a reason */\n  color: var(--text);',
    ],
  ])('refuses %s', async (_what, declarations) => {
    expect(await refused(declarations)).not.toEqual([])
  })

  it.each([
    ['tokens', 'padding: var(--space-2); font-size: var(--fs-sm); line-height: var(--lh-sm);'],
    ['a border width', 'border: 1px solid var(--border); outline: 2px solid var(--accent);'],
    [
      'an outline whose width only contains a zero',
      'outline: 10px solid var(--accent); outline-width: 0.5px;',
    ],
    ['a round radius', 'border-radius: 50%;'],
    ['a component dimension', 'width: 460px; min-height: 2ch;'],
    ['zero, auto and a ratio', 'margin: 0 auto; line-height: 1;'],
    ['the reset of a button s font', 'font: inherit;'],
    ['a token mix', 'background: color-mix(in srgb, var(--accent) 12%, var(--surface));'],
    [
      'an exception that says why',
      '/* stylelint-disable-next-line color-no-hex -- a reason */\n  color: #fff;',
    ],
  ])('lets %s through', async (_what, declarations) => {
    expect(await refused(declarations)).toEqual([])
  })
})
