import { useState, useEffect } from 'react'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { GlobalDatePicker } from '@/components/ui/GlobalDatePicker'
import { useSystemStore } from '@/stores/useSystemStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useErrorStore } from '@/stores/useErrorStore'
import { api } from '@/api/client'
import { Dashboard } from './Dashboard'
import { Alerts } from './Alerts'
import { Levels } from './Levels'
import { Zones } from './Zones'
import { Gaps } from './Gaps'
import { Conditions } from './Conditions'
import { Backtest } from './Backtest'
import { TradingProfiles } from './TradingProfiles'
import { Errors } from './Errors'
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

export function MainView() {
  const { activeTab, setActiveTab, activeProfileName, hasRestrictions, setActiveProfile, globalDate, isHistoricalMode, fetchMarketStatus, isMarketOpen } = useSystemStore()
  const { summary } = usePositionsStore()
  const { getTodayAlertsCount } = useAlertsStore()
  const { unreadCount: errorUnreadCount } = useErrorStore()
  const [showManualTrade, setShowManualTrade] = useState(false)
  const [editingOrder, setEditingOrder] = useState<any>(null)

  const todayAlertsCount = getTodayAlertsCount()
  const dateTitle = formatDateForTitle(globalDate)
  const isHistorical = isHistoricalMode()
  const marketOpen = isMarketOpen()

  // Can only open positions when market is open AND viewing live (today)
  const canOpenPosition = marketOpen && !isHistorical

  // Fetch active profile on mount
  useEffect(() => {
    api.getActiveProfile().then((profile) => {
      const restrictions = profile.settings?.management?.restrictions || []
      setActiveProfile(profile.name, restrictions.length > 0)
    }).catch((err) => {
      console.error('Failed to fetch active profile:', err)
      setActiveProfile(null, false)
    })
  }, [setActiveProfile])

  // Fetch market status on mount and poll every minute
  useEffect(() => {
    fetchMarketStatus()
    const interval = setInterval(fetchMarketStatus, 60000) // Poll every minute
    return () => clearInterval(interval)
  }, [fetchMarketStatus])

  const handleEditPendingOrder = (order: any) => {
    setEditingOrder({
      id: order.id,
      ticker: order.ticker,
      direction: order.direction,
      limit_price: order.limit_price,
      price_stop_loss: order.price_stop_loss,
      price_profit_target: order.price_profit_target,
      price_breakeven: order.price_breakeven,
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
        <div className="flex items-start gap-4">
          {/* Group 1: Date-dependent tabs with date picker and profiles */}
          <div className="border border-border/50 rounded-lg p-2 bg-card/30">
            <Tabs className="w-auto">
              <TabsList>
                <TabsTrigger
                  active={activeTab === 'dashboard'}
                  onClick={() => setActiveTab('dashboard')}
                  className={activeTab === 'dashboard' ? 'bg-green-600 text-white' : ''}
                  style={{ borderRight: '1px solid rgba(255,255,255,0.2)', marginRight: '8px', paddingRight: '12px' }}
                >
                  Dashboard
                  {summary && summary.open_count > 0 && dateTitle === 'Today' && activeTab !== 'dashboard' && (
                    <Badge variant="default" className="ml-2">
                      {summary.open_count}
                    </Badge>
                  )}
                </TabsTrigger>
                <TabsTrigger
                  active={activeTab === 'alerts'}
                  onClick={() => setActiveTab('alerts')}
                >
                  Alerts
                  {todayAlertsCount > 0 && dateTitle === 'Today' && activeTab !== 'alerts' && (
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
                <TabsTrigger
                  active={activeTab === 'profiles'}
                  onClick={() => setActiveTab('profiles')}
                >
                  Profiles
                </TabsTrigger>
              </TabsList>
            </Tabs>
            <div className="mt-2 ml-[5px] flex items-center justify-between">
              <GlobalDatePicker />
              {!isHistorical && (
                <div className="flex items-center gap-2 text-sm mr-2">
                  <span className="text-muted-foreground">Active:</span>
                  <span className="font-medium">{activeProfileName || 'None'}</span>
                  {hasRestrictions && (
                    <span className="text-red-500 font-medium">Restrictions active</span>
                  )}
                </div>
              )}
            </div>
          </div>

          {/* Backtester and Errors tabs - standalone */}
          <Tabs className="w-auto mt-[9px]">
            <TabsList>
              <TabsTrigger
                active={activeTab === 'backtest'}
                onClick={() => setActiveTab('backtest')}
                className="bg-black text-green-600 hover:bg-gray-900 hover:text-green-500"
              >
                Backtester
              </TabsTrigger>
              <TabsTrigger
                active={activeTab === 'errors'}
                onClick={() => setActiveTab('errors')}
                className="ml-[5px] bg-black text-red-600 hover:bg-gray-900 hover:text-red-500"
              >
                Errors
                {errorUnreadCount > 0 && (
                  <Badge className="ml-2 bg-red-600 text-white hover:bg-red-700">
                    {errorUnreadCount}
                  </Badge>
                )}
              </TabsTrigger>
            </TabsList>
          </Tabs>
        </div>

        {/* Right side: Open Position button - hidden in historical mode */}
        {!isHistorical && (
          <div className="flex flex-col items-center gap-2 shrink-0">
            <Button
              onClick={() => setShowManualTrade(true)}
              disabled={!canOpenPosition}
              className="mt-[5px] bg-green-600 hover:bg-green-700 text-white font-semibold shadow-lg whitespace-nowrap disabled:opacity-50 disabled:cursor-not-allowed"
              size="lg"
            >
              Open Position
            </Button>
          </div>
        )}
      </div>

      {activeTab === 'dashboard' && <Dashboard onEditPendingOrder={handleEditPendingOrder} />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'levels' && <Levels />}
      {activeTab === 'zones' && <Zones />}
      {activeTab === 'gaps' && <Gaps />}
      {activeTab === 'conditions' && <Conditions />}
      {activeTab === 'backtest' && <Backtest />}
      {activeTab === 'profiles' && <TradingProfiles />}
      {activeTab === 'errors' && <Errors />}

      <ManualTradeDialog
        open={showManualTrade}
        onOpenChange={handleDialogClose}
        editingOrder={editingOrder}
      />
    </div>
  )
}
