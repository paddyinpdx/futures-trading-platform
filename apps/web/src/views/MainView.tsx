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
import { Zones } from './Zones'
import { Gaps } from './Gaps'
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
      <div className="flex items-start justify-between gap-4 mb-6">
        {/* Left side: Tab groups */}
        <div className="flex items-end gap-4">
          {/* Group 1: Dashboard */}
          <Tabs className="w-auto self-start mt-2">
            <TabsList className="bg-green-900/40 border border-green-500/30">
              <TabsTrigger
                active={activeTab === 'dashboard'}
                onClick={() => setActiveTab('dashboard')}
                className={activeTab === 'dashboard' ? 'bg-green-600 text-white' : ''}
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

          {/* Group 2: Date-dependent tabs with date picker - single bordered container */}
          <div className="border border-border/50 rounded-lg p-2 bg-card/30">
            <Tabs className="w-auto">
              <TabsList>
                <TabsTrigger
                  active={activeTab === 'trades'}
                  onClick={() => setActiveTab('trades')}
                  style={{ borderRight: '1px solid rgba(255,255,255,0.2)', marginRight: '8px', paddingRight: '12px' }}
                >
                  Historical Trades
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
                  active={activeTab === 'gaps'}
                  onClick={() => setActiveTab('gaps')}
                >
                  Gaps
                </TabsTrigger>
                <TabsTrigger
                  active={activeTab === 'conditions'}
                  onClick={() => setActiveTab('conditions')}
                >
                  Conditions
                </TabsTrigger>
              </TabsList>
            </Tabs>
            <div className="mt-2 ml-[5px]">
              <GlobalDatePicker />
            </div>
          </div>

          {/* Group 3: Tools (own date handling) */}
          <Tabs className="w-auto self-start mt-2">
            <TabsList>
              <TabsTrigger
                active={activeTab === 'profiles'}
                onClick={() => setActiveTab('profiles')}
              >
                Profiles
              </TabsTrigger>
              <TabsTrigger
                active={activeTab === 'backtest'}
                onClick={() => setActiveTab('backtest')}
              >
                Backtester
              </TabsTrigger>
              <TabsTrigger
                active={activeTab === 'history'}
                onClick={() => setActiveTab('history')}
              >
                Backtest History
              </TabsTrigger>
              <TabsTrigger
                active={activeTab === 'reports'}
                onClick={() => setActiveTab('reports')}
              >
                Reports
              </TabsTrigger>
              <TabsTrigger
                active={activeTab === 'simulator'}
                onClick={() => setActiveTab('simulator')}
              >
                Simulator
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        {/* Right side: Open Position button and approval checkbox */}
        <div className="flex flex-col items-center gap-2 shrink-0">
          <Button
            onClick={() => setShowManualTrade(true)}
            disabled={!marketOpen}
            className="mt-[5px] bg-green-600 hover:bg-green-700 text-white font-semibold shadow-lg whitespace-nowrap disabled:opacity-50 disabled:cursor-not-allowed"
            size="lg"
          >
            Open Position
          </Button>
          <label className="flex items-center gap-2 cursor-pointer text-sm">
            <input
              type="checkbox"
              checked={requireApproval}
              onChange={(e) => handleRequireApprovalChange(e.target.checked)}
              className="w-4 h-4 rounded border-border accent-amber-500"
            />
            <span className={requireApproval ? 'text-amber-500 font-medium' : 'text-muted-foreground'}>
              Require Approval
            </span>
          </label>
        </div>
      </div>

      {activeTab === 'dashboard' && <Dashboard onEditPendingOrder={handleEditPendingOrder} />}
      {activeTab === 'trades' && <Trades />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'levels' && <Levels />}
      {activeTab === 'zones' && <Zones />}
      {activeTab === 'gaps' && <Gaps />}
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
