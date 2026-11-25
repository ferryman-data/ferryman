Redoc.init(
  'openapi.json',
  {
    theme: {
      typography: {
        fontFamily: "'Inter', system-ui, -apple-system, sans-serif",
        headings: { fontFamily: "'Inter', system-ui, -apple-system, sans-serif", fontWeight: '600' },
        code: { fontFamily: "'Geist Mono', ui-monospace, SFMono-Regular, Menlo, monospace" },
      },
    },
  },
  document.getElementById('redoc'),
)
