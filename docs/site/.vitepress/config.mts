import { readFileSync } from 'node:fs'
import { defineConfig } from 'vitepress'

// The release's version, read where it lives (engine/pyproject.toml, bumped only by the release
// PR) and never written here: the guide is built from each release's tag.
const version = readFileSync(new URL('../../../engine/pyproject.toml', import.meta.url), 'utf8').match(
  /^version = "([^"]+)"/m,
)?.[1]
if (!version) throw new Error('No version in engine/pyproject.toml')

// The user and operator guide, published to GitHub Pages from each release's tag
// (.github/workflows/docs.yml). Pages are the README's sections, moved here; the decision
// records and specs stay in the repository.
export default defineConfig({
  title: 'Ferryman',
  description: 'Copy tables between databases on a schedule.',
  // GitHub Pages serves a project site under the repository's name.
  base: '/ferryman/',
  cleanUrls: true,
  // Every other dead link fails the build; links to the local stack (localhost:5180) are meant.
  ignoreDeadLinks: 'localhostLinks',
  lastUpdated: false,
  markdown: {
    // CHANGELOG.md is written from commit messages, which are text: an angle-bracketed word in
    // one (FERRYMAN_SECRET_<NAME>) is shown as written, never read as HTML, which Vue then fails
    // to compile.
    config(md) {
      for (const rule of ['html_inline', 'html_block'] as const) {
        const render = md.renderer.rules[rule]!
        md.renderer.rules[rule] = (tokens, idx, options, env, self) =>
          env.relativePath === 'changelog.md'
            ? md.utils.escapeHtml(tokens[idx].content)
            : render(tokens, idx, options, env, self)
      }
    },
  },
  themeConfig: {
    search: { provider: 'local' },
    nav: [{ text: `v${version}`, link: '/changelog' }],
    outline: [2, 3],
    sidebar: [
      {
        text: 'Guide',
        items: [
          { text: 'Overview', link: '/' },
          { text: 'Connectors', link: '/connectors' },
          { text: 'Using Ferryman', link: '/using' },
          { text: 'Cloud sign-in', link: '/cloud-sign-in' },
        ],
      },
      {
        text: 'Running it',
        items: [
          { text: 'Running locally', link: '/running-locally' },
          { text: 'Deployment', link: '/deployment' },
          { text: 'Configuration', link: '/configuration' },
          { text: 'Operating notes', link: '/operations' },
          { text: 'Known limits', link: '/limits' },
        ],
      },
      {
        text: 'Releases',
        // CHANGELOG.md, written by release-please, included at build time: never a copy.
        items: [{ text: 'Changelog', link: '/changelog' }],
      },
    ],
  },
})
