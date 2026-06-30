import { api } from '@/api/client'
import type { EditableTarget, Position } from '@/api/types'
import { ManualTradeDialog } from '@/components/trading/ManualTradeDialog'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { GlobalDatePicker } from '@/components/ui/GlobalDatePicker'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { formatDateForTitle } from '@/lib/utils'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { useEffect, useState } from 'react'
import { Alerts } from './Alerts'
import { Backtest } from './Backtest'
import { Confluence } from './Confluence'
import { Dashboard } from './Dashboard'
import { Gaps } from './Gaps'
import { Levels } from './Levels'
import { TradingProfiles } from './TradingProfiles'
import { Zones } from './Zones'

export function MainView() {
  const {
    activeTab,
    setActiveTab,
    setActiveProfile,
    globalDate,
    isHistoricalMode,
    isMarketOpen,
    fetchMarketStatus,
  } = useSystemStore()
  const { summary } = usePositionsStore()
  const { getTodayAlertsCount } = useAlertsStore()
  const [showManualTrade, setShowManualTrade] = useState(false)
  const [editingOrder, setEditingOrder] = useState<
    {
      id: string
      ticker: string
      direction: 'long' | 'short'
      limit_price: number
      stop_price?: number | null
      price_profit_target?: number | null
      trading_account?: string
      quantity?: number
      targets?: EditableTarget[]
    } | null
  >(null)

  const todayAlertsCount = getTodayAlertsCount()
  const dateTitle = formatDateForTitle(globalDate)
  const isHistorical = isHistoricalMode()
  // Can only open positions when market is open AND viewing live (today)
  const canOpenPosition = isMarketOpen() && !isHistorical

  // Fetch active profile on mount
  useEffect(() => {
    api.getActiveProfile().then((profile) => {
      const ticker = profile.settings?.position?.ticker ?? null
      setActiveProfile(profile.name, ticker)
    }).catch((err) => {
      console.error('Failed to fetch active profile:', err)
      setActiveProfile(null)
    })
  }, [setActiveProfile])

  // Fetch market status on mount and poll every minute
  useEffect(() => {
    fetchMarketStatus()
    const interval = setInterval(fetchMarketStatus, 60000) // Poll every minute
    return () => clearInterval(interval)
  }, [fetchMarketStatus])

  const handleEditPendingOrder = (order: Position) => {
    setEditingOrder({
      id: order.id,
      ticker: order.ticker,
      direction: order.direction as 'long' | 'short',
      limit_price: order.limit_price ?? 0,
      stop_price: order.stop?.price,
      price_profit_target: order.price_profit_target,
      trading_account: order.trading_account,
      quantity: order.initial_quantity,
      targets: order.targets
        ?.filter((t) => t.origin !== 'placeholder' && t.quantity > 0)
        .map((t) => ({
          points: t.points,
          quantity: t.quantity,
          level: t.level?.name,
          price: t.price,
        })),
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
    <div className='w-full'>
      {/* Tab Navigation Row */}
      <div className='flex items-start justify-between gap-4 mb-6'>
        {/* Left side: Tab groups */}
        <div className='flex items-start gap-4'>
          {/* Group 1: Date-dependent tabs with date picker and profiles */}
          <div className='border border-border/50 rounded-lg p-2 bg-card/30'>
            <Tabs className='w-auto'>
              <TabsList>
                <TabsTrigger
                  active={activeTab === 'dashboard'}
                  onClick={() => setActiveTab('dashboard')}
                  className={activeTab === 'dashboard' ? 'bg-green-600 text-white' : ''}
                  style={{
                    borderRight: '1px solid rgba(255,255,255,0.2)',
                    marginRight: '8px',
                    paddingRight: '12px',
                  }}
                >
                  Dashboard
                  {summary && summary.open_count > 0 && dateTitle === 'Today'
                    && activeTab !== 'dashboard' && (
                    <Badge variant='default' className='ml-2'>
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
                    <Badge className='ml-2 bg-red-600 text-white hover:bg-red-700'>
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
                  active={activeTab === 'confluence'}
                  onClick={() => setActiveTab('confluence')}
                >
                  Confluence
                </TabsTrigger>
                <TabsTrigger
                  active={activeTab === 'profiles'}
                  onClick={() => setActiveTab('profiles')}
                >
                  Profiles
                </TabsTrigger>
                <TabsTrigger
                  active={activeTab === 'backtest'}
                  onClick={() => setActiveTab('backtest')}
                  className='bg-black text-green-600 hover:bg-gray-900 hover:text-green-500'
                  style={{
                    borderLeft: '1px solid rgba(255,255,255,0.2)',
                    marginLeft: '8px',
                    paddingLeft: '12px',
                  }}
                >
                  Backtester
                </TabsTrigger>
              </TabsList>
            </Tabs>
            <div className='mt-2 ml-[5px]'>
              <GlobalDatePicker />
            </div>
          </div>
        </div>

        {/* Right side: Open Position button - hidden in historical mode */}
        {!isHistorical && (
          <div className='flex flex-col items-center gap-2 shrink-0'>
            <Button
              onClick={() => setShowManualTrade(true)}
              disabled={!canOpenPosition}
              className='mt-[5px] bg-green-600 hover:bg-green-700 text-white font-semibold shadow-lg whitespace-nowrap disabled:opacity-50 disabled:cursor-not-allowed'
              size='lg'
            >
              Open Position
            </Button>
          </div>
        )}
      </div>

      {activeTab === 'dashboard' && <Dashboard onEditPendingOrder={handleEditPendingOrder} />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'zones' && <Zones />}
      {activeTab === 'gaps' && <Gaps />}
      {activeTab === 'levels' && <Levels />}
      {activeTab === 'backtest' && <Backtest />}
      {activeTab === 'profiles' && <TradingProfiles />}
      {activeTab === 'confluence' && <Confluence />}

      <ManualTradeDialog
        open={showManualTrade}
        onOpenChange={handleDialogClose}
        editingOrder={editingOrder}
      />
    </div>
  )
}
