import { AppShell } from './components/layout/AppShell'
import { MainView } from './views/MainView'
import { useWebSocket } from './hooks/useWebSocket'

function App() {
  // Initialize WebSocket connection
  useWebSocket()

  return (
    <AppShell>
      <MainView />
    </AppShell>
  )
}

export default App
