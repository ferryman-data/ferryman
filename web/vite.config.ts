import { configDefaults, defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Dev proxy: the SPA calls the API on relative paths so the browser sees one origin
// (session cookies just work, no CORS). In prod the SPA is served same-origin as the API.
// VITE_API_TARGET lets docker-compose point the proxy at the `api` service.
//
// Only /api is proxied, and the prefix is stripped before forwarding (API routes are
// unprefixed). Proxying bare paths like /pipelines would shadow the SPA's own routes:
// a hard refresh there returned the API's JSON instead of index.html.
const apiTarget = process.env.VITE_API_TARGET ?? 'http://localhost:8000'

export default defineConfig({
  plugins: [react()],
  build: {
    // Never inline an asset as a data: URI. The content security policy names only 'self'
    // (security-headers.conf), which refuses a data: font, and the fonts' smallest subsets
    // (a few kB each) are under Vite's default limit.
    assetsInlineLimit: 0,
  },
  server: {
    host: true,
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
        // X-Forwarded-For, as nginx sends in production, so the API sees the browser's address.
        xfwd: true,
        rewrite: (path) => path.replace(/^\/api/, ''),
      },
    },
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
    // Stylesheets are emptied for tests, except the app's own when a test reads it as text
    // (breakpoints.test.ts): no component imports it, so nothing else is affected.
    css: { include: /src\/index\.css/ },
    // Playwright's specs (npm run e2e), which need a running stack.
    exclude: [...configDefaults.exclude, 'e2e/**'],
  },
})
