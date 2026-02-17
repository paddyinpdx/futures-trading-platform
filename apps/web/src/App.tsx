import { useEffect } from 'react'
import { GapWarningBanner } from './components/common/GapWarningBanner'
import { AppShell } from './components/layout/AppShell'
import { TradeConfirmationModal } from './components/trading/TradeConfirmationModal'
import { useWebSocket } from './hooks/useWebSocket'
import { useAuthStore } from './stores/useAuthStore'
import { MainView } from './views/MainView'

function AuthenticatedApp() {
  useWebSocket()

  return (
    <>
      <GapWarningBanner />
      <AppShell>
        <MainView />
      </AppShell>
      <TradeConfirmationModal />
    </>
  )
}

function App() {
  const { isAuthenticated, isLoading, checkAuth, handleCallback, login } = useAuthStore()

  useEffect(() => {
    // Handle OAuth callback
    const params = new URLSearchParams(window.location.search)
    const code = params.get('code')

    if (code && window.location.pathname === '/auth/callback') {
      handleCallback(code).then((success) => {
        // Clear URL params after handling
        window.history.replaceState({}, '', '/')
        if (!success) {
          console.error('Auth callback failed')
        }
      })
      return
    }

    // Check existing auth state
    checkAuth()
  }, [checkAuth, handleCallback])

  if (isLoading) {
    return (
      <div
        style={{
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          height: '100vh',
          color: '#888',
        }}
      >
        Authenticating...
      </div>
    )
  }

  if (!isAuthenticated) {
    return (
      <div
        style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', height: '100vh' }}
      >
        <button
          onClick={() => login()}
          type='button'
          style={{
            padding: '12px 32px',
            fontSize: '16px',
            cursor: 'pointer',
            background: '#2563eb',
            color: 'white',
            border: 'none',
            borderRadius: '8px',
          }}
        >
          Login
        </button>
      </div>
    )
  }

  return <AuthenticatedApp />
}

export default App
