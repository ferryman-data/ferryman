/// <reference types="vitest/config" />
import { defineConfig } from 'vitest/config'
import react from '@vitejs/plugin-react'

// Dev proxy: the SPA calls the API on relative paths so the browser sees one origin
// (session cookies just work, no CORS). In prod the SPA is served same-origin as the API.
// VITE_API_TARGET lets docker-compose point the proxy at the `api` service.
const apiTarget = process.env.VITE_API_TARGET ?? 'http://localhost:8000'
const apiPaths = ['/auth', '/me', '/health', '/catalog', '/connections', '/pipelines', '/runs']

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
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
