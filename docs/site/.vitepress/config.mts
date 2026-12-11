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
// Served at the root of its own domain, https://docs.ferrymandata.dev/.
const base = '/'

export default defineConfig({
  title: 'Ferryman',
  description: 'Copy tables between databases on a schedule.',
  base,
  // The mark (docs/brand), in the dark colors in a dark browser. head isn't given the base, unlike the logo.
  head: [['link', { rel: 'icon', type: 'image/svg+xml', href: `${base}favicon.svg` }]],
  cleanUrls: true,
  // Every other dead link fails the build; links to the local stack (localhost:5180) are meant.
  ignoreDeadLinks: 'localhostLinks',
  lastUpdated: false,
  markdown: {
    // CHANGELOG.md is written from commit messages, which are text: an angle-bracketed word in
    // one (FERRYMAN_SECRET_<NAME>) is shown as written, never read as HTML, which Vue then fails
    // to compile. Double braces in one (a job's parameter) are kept from Vue by the page itself,
    // which includes the changelog in a v-pre block.
    config(md) {
      // A copied example names the release this guide was built from. The pages say X.Y.Z, as
      // .env.example does, so they read right on GitHub and the version is still written nowhere.
      md.core.ruler.before('normalize', 'release-version', (state) => {
        state.src = state.src.replace(/(FERRYMAN_VERSION=|ferryman-api:|charts\/ferryman --version )X\.Y\.Z/g, `$1${version}`)
      })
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
    // The mark (docs/brand), on light and on dark; the title beside it names it.
    logo: { light: '/logo.svg', dark: '/logo-dark.svg', alt: '' },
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
          { text: 'Secret stores', link: '/secret-stores' },
          { text: 'As files', link: '/files' },
        ],
      },
      {
        text: 'Running it',
        items: [
          { text: 'Running locally', link: '/running-locally' },
          { text: 'Deployment', link: '/deployment' },
          { text: 'Configuration', link: '/configuration' },
          { text: 'Operating notes', link: '/operations' },
          { text: 'Backup and restore', link: '/backup' },
          { text: 'Known limits', link: '/limits' },
          { text: 'Benchmark', link: '/benchmark' },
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
