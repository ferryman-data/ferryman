import { defineConfig } from 'vitepress'

// The user and operator guide, published to GitHub Pages from each release's tag
// (.github/workflows/docs.yml). Pages are the README's sections, moved here; the decision
// records and specs stay in the repository.
export default defineConfig({
  title: 'DataRoute',
  description: 'Copy tables between databases on a schedule.',
  // GitHub Pages serves a project site under the repository's name.
  base: '/DataRoute/',
  cleanUrls: true,
  // Every other dead link fails the build; links to the local stack (localhost:5180) are meant.
  ignoreDeadLinks: 'localhostLinks',
  lastUpdated: false,
  themeConfig: {
    search: { provider: 'local' },
    outline: [2, 3],
    sidebar: [
      {
        text: 'Guide',
        items: [
          { text: 'Overview', link: '/' },
          { text: 'Connectors', link: '/connectors' },
          { text: 'Using DataRoute', link: '/using' },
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
    ],
  },
})
