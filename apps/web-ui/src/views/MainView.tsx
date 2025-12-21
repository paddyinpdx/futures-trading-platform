import { useState } from 'react'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { useSystemStore } from '@/stores/useSystemStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { Dashboard } from './Dashboard'
import { Trades } from './Trades'
import { Alerts } from './Alerts'
import { Levels } from './Levels'
import { Report } from './Report'
import { Backtest } from './Backtest'
import { Simulator } from './Simulator'
import { ManualTradeDialog } from '@/components/trading/ManualTradeDialog'

export function MainView() {
  const { activeTab, setActiveTab } = useSystemStore()
  const { summary } = usePositionsStore()
  const { getTodayAlertsCount } = useAlertsStore()
  const [showManualTrade, setShowManualTrade] = useState(false)

  const todayAlertsCount = getTodayAlertsCount()

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <Tabs>
          <TabsList>
          <TabsTrigger
            active={activeTab === 'dashboard'}
            onClick={() => setActiveTab('dashboard')}
          >
            Dashboard
            {summary && summary.open_count > 0 && (
              <Badge variant="default" className="ml-2">
                {summary.open_count}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'trades'}
            onClick={() => setActiveTab('trades')}
          >
            Historical Trades
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'alerts'}
            onClick={() => setActiveTab('alerts')}
          >
            Alerts
            {todayAlertsCount > 0 && (
              <Badge className="ml-2 bg-red-600 text-white hover:bg-red-700">
                {todayAlertsCount}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'levels'}
            onClick={() => setActiveTab('levels')}
          >
            Levels & Zones
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'reports'}
            onClick={() => setActiveTab('reports')}
          >
            Reports
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'backtest'}
            onClick={() => setActiveTab('backtest')}
          >
            Backtester
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'simulator'}
            onClick={() => setActiveTab('simulator')}
          >
            Simulator
          </TabsTrigger>
        </TabsList>
      </Tabs>

      <Button
        onClick={() => setShowManualTrade(true)}
        className="bg-green-600 hover:bg-green-700 text-white font-semibold shadow-lg whitespace-nowrap"
        size="lg"
      >
        Open Position
      </Button>
    </div>

      {activeTab === 'dashboard' && <Dashboard />}
      {activeTab === 'trades' && <Trades />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'levels' && <Levels />}
      {activeTab === 'reports' && <Report />}
      {activeTab === 'backtest' && <Backtest />}
      {activeTab === 'simulator' && <Simulator />}

      <ManualTradeDialog
        open={showManualTrade}
        onOpenChange={setShowManualTrade}
      />
    </div>
  )
}
