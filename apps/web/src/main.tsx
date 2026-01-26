import { StrictMode, useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { Toaster } from 'sonner'
import './index.css'
import App from './App.tsx'

// Enable dark mode by default
// eslint-disable-next-line react-refresh/only-export-components
function Root() {
  useEffect(() => {
    document.documentElement.classList.add('dark')
  }, [])

  return (
    <>
      <App />
      <Toaster
        position="top-center"
        richColors
        toastOptions={{
          style: {
            marginTop: '10rem',
          },
        }}
      />
    </>
  )
}

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Root />
  </StrictMode>,
)
