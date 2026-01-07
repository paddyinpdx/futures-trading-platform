import { useState, useEffect } from 'react'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { GlobalDatePicker } from '@/components/ui/GlobalDatePicker'
import { useSystemStore } from '@/stores/useSystemStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { api } from '@/api/client'
import { Dashboard } from './Dashboard'
import { Trades } from './Trades'
import { Alerts } from './Alerts'
import { Levels } from './Levels'
import { ZonesAndGaps } from './ZonesAndGaps'
import { Conditions } from './Conditions'
import { Report } from './Report'
import { Backtest } from './Backtest'
import { Simulator } from './Simulator'
import { TradingProfiles } from './TradingProfiles'
import { BacktestHistory } from './BacktestHistory'
import { ManualTradeDialog } from '@/components/trading/ManualTradeDialog'

// Format date for tab titles
function formatDateForTitle(dateStr: string): string {
  const today = new Date()
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`

  if (dateStr === todayStr) {
    return 'Today'
  }

  const date = new Date(dateStr + 'T12:00:00') // Add time to avoid timezone issues
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

// Check if market is open (9:30 AM - 4:00 PM ET)
function isMarketOpen(): boolean {
  const now = new Date()

  // Get ET time components using formatToParts
  const formatter = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    hour: 'numeric',
    minute: 'numeric',
    weekday: 'short',
    hour12: false
  })

  const parts = formatter.formatToParts(now)
  const weekday = parts.find(p => p.type === 'weekday')?.value
  const hour = parseInt(parts.find(p => p.type === 'hour')?.value || '0')
  const minute = parseInt(parts.find(p => p.type === 'minute')?.value || '0')

  // Weekend check
  if (weekday === 'Sat' || weekday === 'Sun') return false

  // Market hours: 9:30 AM - 4:00 PM ET
  const currentMinutes = hour * 60 + minute
  const marketOpen = 9 * 60 + 30  // 9:30 AM
  const marketClose = 16 * 60      // 4:00 PM

  return currentMinutes >= marketOpen && currentMinutes < marketClose
}

export function MainView() {
  const { activeTab, setActiveTab, requireApproval, setRequireApproval, globalDate } = useSystemStore()
  const { summary } = usePositionsStore()
  const { getTodayAlertsCount } = useAlertsStore()
  const [showManualTrade, setShowManualTrade] = useState(false)
  const [editingOrder, setEditingOrder] = useState<any>(null)
  const [marketOpen, setMarketOpen] = useState(isMarketOpen())

  const todayAlertsCount = getTodayAlertsCount()
  const dateTitle = formatDateForTitle(globalDate)

  // Fetch initial require approval state
  useEffect(() => {
    api.getRequireApproval().then((data) => {
      setRequireApproval(data.require_approval)
    }).catch((err) => {
      console.error('Failed to fetch require approval setting:', err)
    })
  }, [setRequireApproval])

  // Update market status every minute
  useEffect(() => {
    const interval = setInterval(() => {
      setMarketOpen(isMarketOpen())
    }, 60000) // Check every minute

    return () => clearInterval(interval)
  }, [])

  const handleRequireApprovalChange = async (checked: boolean) => {
    try {
      const result = await api.setRequireApproval(checked)
      setRequireApproval(result.require_approval)
    } catch (err) {
      console.error('Failed to update require approval setting:', err)
    }
  }

  const handleEditPendingOrder = (order: any) => {
    setEditingOrder({
      id: order.id,
      ticker: order.ticker,
      direction: order.direction || (order.option_type?.toLowerCase() === 'call' ? 'bullish' : 'bearish'),
      limit_price: order.limit_price,
      spx_stop_loss: order.spx_stop_loss,
      spx_profit_target: order.spx_profit_target,
      spx_breakeven_price: order.spx_breakeven_price,
      trading_account: order.trading_account,
    })
    setShowManualTrade(true)
  }

  const handleDialogClose = (open: boolean) => {
    setShowManualTrade(open)
    if (!open) {
      setEditingOrder(null)
    }
  }

  return (
    <div className="w-full">
      {/* Tab Navigation Row */}
      <div className="flex items-center mb-4">
        {/* Group 1: Dashboard (always today) */}
        <Tabs className="w-auto">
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
          </TabsList>
        </Tabs>

        {/* Spacer */}
        <div className="w-4" />

        {/* Group 2: Historical data tabs (use global date) */}
        <Tabs className="w-auto">
          <TabsList>
            <TabsTrigger
              active={activeTab === 'trades'}
              onClick={() => setActiveTab('trades')}
            >
              Trades
            </TabsTrigger>
            <TabsTrigger
              active={activeTab === 'alerts'}
              onClick={() => setActiveTab('alerts')}
            >
              Alerts
              {todayAlertsCount > 0 && dateTitle === 'Today' && (
                <Badge className="ml-2 bg-red-600 text-white hover:bg-red-700">
                  {todayAlertsCount}
                </Badge>
              )}
            </TabsTrigger>
            <TabsTrigger
              active={activeTab === 'levels'}
              onClick={() => setActiveTab('levels')}
            >
              Levels
            </TabsTrigger>
            <TabsTrigger
              active={activeTab === 'zones'}
              onClick={() => setActiveTab('zones')}
            >
              Zones
            </TabsTrigger>
            <TabsTrigger
              active={activeTab === 'conditions'}
              onClick={() => setActiveTab('conditions')}
            >
              Conditions
            </TabsTrigger>
          </TabsList>
        </Tabs>

        {/* Spacer */}
        <div className="w-4" />

        {/* Group 3: Tools (own date handling) */}
        <Tabs className="w-auto">
          <TabsList>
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
            <TabsTrigger
              active={activeTab === 'profiles'}
              onClick={() => setActiveTab('profiles')}
            >
              Profiles
            </TabsTrigger>
            <TabsTrigger
              active={activeTab === 'history'}
              onClick={() => setActiveTab('history')}
            >
              History
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </div>

      {/* Date Picker and Action Buttons Row */}
      <div className="flex items-center justify-between mb-6">
        {/* Global Date Picker - aligned under Group 2 */}
        <div className="flex items-center">
          {/* Invisible spacer matching Dashboard tab */}
          <div className="invisible">
            <Tabs>
              <TabsList>
                <TabsTrigger active={false} onClick={() => {}}>
                  Dashboard
                  {summary && summary.open_count > 0 && (
                    <Badge variant="default" className="ml-2">
                      {summary.open_count}
                    </Badge>
                  )}
                </TabsTrigger>
              </TabsList>
            </Tabs>
          </div>
          <div className="w-4 shrink-0" />
          <GlobalDatePicker />
        </div>

        {/* Action Buttons */}
        <div className="flex items-center gap-3">
          <Button
            onClick={() => handleRequireApprovalChange(!requireApproval)}
            size="lg"
            className={`
              font-semibold shadow-lg whitespace-nowrap transition-all
              ${requireApproval
                ? 'bg-amber-500 hover:bg-amber-600 text-white animate-pulse'
                : 'bg-muted hover:bg-muted/80 text-muted-foreground border border-border'
              }
            `}
          >
            Orders Require Approval
          </Button>

          <Button
            onClick={() => setShowManualTrade(true)}
            disabled={!marketOpen}
            className="bg-green-600 hover:bg-green-700 text-white font-semibold shadow-lg whitespace-nowrap disabled:opacity-50 disabled:cursor-not-allowed"
            size="lg"
          >
            Open Position
          </Button>
        </div>
      </div>

      {activeTab === 'dashboard' && <Dashboard onEditPendingOrder={handleEditPendingOrder} />}
      {activeTab === 'trades' && <Trades />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'levels' && <Levels />}
      {activeTab === 'zones' && <ZonesAndGaps />}
      {activeTab === 'conditions' && <Conditions />}
      {activeTab === 'reports' && <Report />}
      {activeTab === 'backtest' && <Backtest />}
      {activeTab === 'simulator' && <Simulator />}
      {activeTab === 'profiles' && <TradingProfiles />}
      {activeTab === 'history' && <BacktestHistory />}

      <ManualTradeDialog
        open={showManualTrade}
        onOpenChange={handleDialogClose}
        editingOrder={editingOrder}
      />
    </div>
  )
}
