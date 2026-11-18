import '@testing-library/jest-dom/vitest'

// jsdom doesn't implement scrollIntoView; the Select uses it to keep the active
// option in view while arrowing. Stub it here rather than guarding production code.
if (!Element.prototype.scrollIntoView) {
  Element.prototype.scrollIntoView = () => {}
}
