import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter } from 'react-router-dom'
// The fonts ship with the app (#316): the five weights the design system uses, every script
// the family has, each file fetched only when a page shows a character from it.
import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/600.css'
import '@fontsource/geist-mono/400.css'
import '@fontsource/geist-mono/500.css'
import './index.css'
import App from './App.tsx'
import { AuthProvider } from './auth/AuthContext'
import { PageBoundary } from './components/ErrorBoundary'
import { ToastProvider } from './toast/ToastContext'
import { loadBackground } from './background'
import { loadTheme, printInLight, showTheme } from './theme'

showTheme(loadTheme()) // set theme before first paint (no flash), from this browser's copy of the choice
loadBackground() // and the signed-in account's background, from this browser's copy
printInLight()

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    {/* What is outside a page's own boundary (Layout's): the shell itself, the sign-in page. */}
    <PageBoundary>
      <BrowserRouter>
        <AuthProvider>
          <ToastProvider>
            <App />
          </ToastProvider>
        </AuthProvider>
      </BrowserRouter>
    </PageBoundary>
  </StrictMode>,
)
