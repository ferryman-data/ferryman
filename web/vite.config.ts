/// <reference types="vitest/config" />
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Dev proxy: the SPA calls the API on relative paths so the browser sees one origin
// (session cookies just work, no CORS). In prod the SPA is served same-origin as the API.
const apiTarget = 'http://localhost:8000'
const apiPaths = ['/auth', '/me', '/health', '/catalog', '/connections', '/pipelines', '/runs']

export default defineConfig({
  plugins: [react()],
  server: {
    proxy: Object.fromEntries(
      apiPaths.map((p) => [p, { target: apiTarget, changeOrigin: true }]),
    ),
  },
  test: {
    environment: 'jsdom',
    globals: true,
    setupFiles: ['./src/test/setup.ts'],
  },
})
