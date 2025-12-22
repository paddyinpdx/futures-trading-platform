import { AppShell } from './components/layout/AppShell'
import { MainView } from './views/MainView'
import { TradeConfirmationModal } from './components/trading/TradeConfirmationModal'
import { useWebSocket } from './hooks/useWebSocket'

function App() {
  // Initialize WebSocket connection
  useWebSocket()

  return (
    <>
      <AppShell>
        <MainView />
      </AppShell>
      <TradeConfirmationModal />
    </>
  )
}

export default App
