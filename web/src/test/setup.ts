import '@testing-library/jest-dom/vitest'

// jsdom doesn't implement scrollIntoView; the Select uses it to keep the active
// option in view while arrowing. Stub it here rather than guarding production code.
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {}
}

// jsdom has no layout and no system setting, but from 31.1.0 it answers matchMedia as a 1024px
// window on a light system would: every test would render the rail and the light theme. Take it
// away, so a test that needs a media query to match stubs matchMedia and names the query, and
// the rest see a browser that can't be asked.
Reflect.deleteProperty(window, 'matchMedia')
