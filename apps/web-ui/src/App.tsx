import { AppShell } from './components/layout/AppShell'
import { MainView } from './views/MainView'
import { TradeConfirmationModal } from './components/trading/TradeConfirmationModal'
import { TestModeBanner } from './components/common/TestModeBanner'
import { GapWarningBanner } from './components/common/GapWarningBanner'
import { useWebSocket } from './hooks/useWebSocket'

function App() {
  // Initialize WebSocket connection
  useWebSocket()

  return (
    <>
      <TestModeBanner />
      <GapWarningBanner />
      <AppShell>
        <MainView />
      </AppShell>
      <TradeConfirmationModal />
    </>
  )
}

export default App
