import { GapWarningBanner } from './components/common/GapWarningBanner'
import { AppShell } from './components/layout/AppShell'
import { TradeConfirmationModal } from './components/trading/TradeConfirmationModal'
import { useWebSocket } from './hooks/useWebSocket'
import { MainView } from './views/MainView'

function App() {
  // Initialize WebSocket connection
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

export default App
