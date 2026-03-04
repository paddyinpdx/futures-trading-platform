import { api } from '@/api/client'
import type { TradingProfile } from '@/api/types'
import { AlertCard } from '@/components/alerts/AlertCard'
import { UploadModal } from '@/components/common/UploadModal'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { formatDateForTitle } from '@/lib/utils'
import { useAlertsFiltersStore } from '@/stores/useAlertsFiltersStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { ALERT_TYPE_MAP, getAlertTypeColor } from '@/utils/alertTypes'
import { Send, Upload, X } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

export function Alerts() {
  const { alerts, loading, fetchAlerts, sourceFilter } = useAlertsStore()
  const { currentPrice, globalDate, isGlobalDateToday, setGlobalDate } = useSystemStore()
  const { excludeBacktest, backtestRunId } = usePositionsStore()

  // Persisted filter state
  const {
    tradeableSearchText,
    setTradeableSearchText,
    informationalSearchText,
    setInformationalSearchText,
    selectedProfile,
    setSelectedProfile,
    hoursFilter,
    setHoursFilter,
  } = useAlertsFiltersStore()

  // Available profiles
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const defaultProfileSet = useRef(false)

  // Helper to get current local time in datetime-local format
  const getCurrentLocalDatetime = () => {
    const now = new Date()
    const year = now.getFullYear()
    const month = String(now.getMonth() + 1).padStart(2, '0')
    const day = String(now.getDate()).padStart(2, '0')
    const hours = String(now.getHours()).padStart(2, '0')
    const minutes = String(now.getMinutes()).padStart(2, '0')
    return `${year}-${month}-${day}T${hours}:${minutes}`
  }

  const { activeProfileTicker } = useSystemStore()
  // Manual alert form state — default ticker to active profile (with TradingView ! suffix)
  const [manualTicker, setManualTicker] = useState(() => `${activeProfileTicker || 'MES'}!`)
  const [manualDirection, setManualDirection] = useState<'bullish' | 'bearish'>('bullish')
  const [manualPattern, setManualPattern] = useState('')
  const [manualConfidence, setManualConfidence] = useState(70)
  const [manualPrice, setManualPrice] = useState('')
  const [manualTimestamp, setManualTimestamp] = useState(getCurrentLocalDatetime)
  const [submittingManual, setSubmittingManual] = useState(false)
  const [showTradeAlertsUpload, setShowTradeAlertsUpload] = useState(false)
  const [showLevelAlertsUpload, setShowLevelAlertsUpload] = useState(false)

  // Helper to format timestamp for API (converts local time to UTC ISO string)
  const formatTimestampForApi = (localDatetime: string): string => {
    if (!localDatetime) return ''
    // datetime-local gives us YYYY-MM-DDTHH:MM in local time (PST)
    // new Date() interprets it as local time, toISOString() converts to UTC
    const date = new Date(localDatetime)
    return date.toISOString()
  }

  // Load profiles on mount
  useEffect(() => {
    api.getTradingProfiles().then((data) => setProfiles(data.profiles)).catch(() => {})
  }, [])

  // Set default profile from source_filter response (once per date change)
  useEffect(() => {
    if (sourceFilter?.profile_name && !selectedProfile && !defaultProfileSet.current) {
      setSelectedProfile(sourceFilter.profile_name)
      defaultProfileSet.current = true
    }
  }, [sourceFilter, selectedProfile, setSelectedProfile])

  // Reset default profile detection when date changes
  useEffect(() => {
    defaultProfileSet.current = false
  }, [globalDate])

  // Fetch alerts when global date or filter params change
  useEffect(() => {
    const runIdParam = !excludeBacktest ? backtestRunId || undefined : undefined
    fetchAlerts(
      globalDate,
      globalDate,
      selectedProfile || undefined,
      hoursFilter,
      excludeBacktest,
      runIdParam,
    )
  }, [fetchAlerts, globalDate, selectedProfile, hoursFilter, excludeBacktest, backtestRunId])

  const handleSubmitManualAlert = async () => {
    if (!manualPattern.trim()) {
      toast.error('Please enter a pattern description')
      return
    }
    const price = manualPrice ? parseFloat(manualPrice) : currentPrice
    if (!price || isNaN(price)) {
      toast.error('Please enter a valid price')
      return
    }

    setSubmittingManual(true)
    try {
      await api.submitManualAlert({
        ticker: manualTicker,
        direction: manualDirection,
        pattern: manualPattern.trim(),
        confidence: manualConfidence,
        price,
        timestamp: manualTimestamp ? formatTimestampForApi(manualTimestamp) : undefined,
      })
      toast.success('Manual alert submitted')
      setManualPattern('')
      setManualPrice('')
      setManualTimestamp(getCurrentLocalDatetime())
      fetchAlerts()
    } catch (error) {
      console.error('Failed to submit manual alert:', error)
      // Show API error message (e.g., RTH validation failure)
      const errorMessage = error instanceof Error ? error.message : 'Failed to submit alert'
      toast.error(errorMessage)
    } finally {
      setSubmittingManual(false)
    }
  }

  // Split alerts into trade alerts and level alerts
  // Trade alerts: actionable alerts (REV, MAC, etc.)
  // Level alerts: informational proximity alerts (approaching levels, etc.)
  const tradeableAlerts = alerts.filter((alert) =>
    // Include all trade-type alerts (REV, MAC, REVM, etc.)
    // Qualification status doesn't affect visibility - all trade alerts should be shown
    alert.alert_type === 'trade'
  )
  const levelAlerts = alerts.filter((alert) => alert.alert_type === 'level')

  // Filter tradeable alerts (with all filters)
  const filteredTradeableAlerts = tradeableAlerts.filter((alert) => {
    // Apply search filter
    if (tradeableSearchText) {
      const searchLower = tradeableSearchText.toLowerCase()
      const matchesSearch = alert.message?.toLowerCase().includes(searchLower)
        || alert.ticker?.toLowerCase().includes(searchLower)
        || alert.source?.toLowerCase().includes(searchLower)
      if (!matchesSearch) return false
    }

    return true
  })

  // Filter level alerts (only search filter)
  const filteredLevelAlerts = levelAlerts.filter((alert) => {
    // Apply search filter
    if (informationalSearchText) {
      const searchLower = informationalSearchText.toLowerCase()
      const matchesSearch = alert.message?.toLowerCase().includes(searchLower)
        || alert.ticker?.toLowerCase().includes(searchLower)
        || alert.source?.toLowerCase().includes(searchLower)
      if (!matchesSearch) return false
    }

    return true
  })

  // Determine if filters are active for tradeable alerts
  const hasActiveFilters = tradeableSearchText.trim() !== ''

  return (
    <div className='space-y-6'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Alerts for {formatDateForTitle(globalDate)}</h2>
      </div>

      {/* SECTION 1: Trade Alerts */}
      <div className='space-y-4'>
        <div className='flex items-center justify-between'>
          <h3 className='text-xl font-semibold'>Trade Alerts</h3>
          <Button
            variant='outline'
            size='sm'
            onClick={() => setShowTradeAlertsUpload(true)}
            title='Upload CSV (auto-detects type)'
          >
            <Upload className='w-4 h-4' />
          </Button>
        </div>

        {/* Manual Alert Submission */}
        <Card className='bg-card/50'>
          <CardContent className='py-3'>
            <div className='flex items-center gap-3 flex-wrap'>
              <span className='text-sm font-medium text-muted-foreground whitespace-nowrap'>
                Submit Manual REV Alert:
              </span>

              {/* Ticker */}
              <select
                value={manualTicker}
                onChange={(e) => setManualTicker(e.target.value)}
                className='px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer w-20'
              >
                <option value='MES!'>MES</option>
                <option value='MNQ!'>MNQ</option>
              </select>

              {/* Direction */}
              <div className='flex rounded-md overflow-hidden border border-border'>
                <button
                  onClick={() => setManualDirection('bullish')}
                  className={`px-3 py-1.5 text-sm font-medium transition-colors ${
                    manualDirection === 'bullish'
                      ? 'bg-green-600 text-white'
                      : 'bg-background text-muted-foreground hover:bg-muted'
                  }`}
                >
                  Bullish
                </button>
                <button
                  onClick={() => setManualDirection('bearish')}
                  className={`px-3 py-1.5 text-sm font-medium transition-colors ${
                    manualDirection === 'bearish'
                      ? 'bg-red-600 text-white'
                      : 'bg-background text-muted-foreground hover:bg-muted'
                  }`}
                >
                  Bearish
                </button>
              </div>

              {/* Pattern */}
              <input
                type='text'
                placeholder='Pattern (e.g., Pin Bar)'
                value={manualPattern}
                onChange={(e) => setManualPattern(e.target.value)}
                className='px-3 py-1.5 text-sm bg-background border border-border rounded w-40'
              />

              {/* Confidence */}
              <input
                type='number'
                min='1'
                max='100'
                value={manualConfidence}
                onChange={(e) => setManualConfidence(parseInt(e.target.value) || 70)}
                className='px-2 py-1.5 text-sm bg-background border border-border rounded w-16 text-center'
                placeholder='Score'
              />

              {/* Price */}
              <input
                type='number'
                step='0.01'
                placeholder={currentPrice ? currentPrice.toFixed(2) : 'Price'}
                value={manualPrice}
                onChange={(e) => setManualPrice(e.target.value)}
                className='px-3 py-1.5 text-sm bg-background border border-border rounded w-24'
              />

              {/* Timestamp */}
              <input
                type='datetime-local'
                value={manualTimestamp}
                onChange={(e) => setManualTimestamp(e.target.value)}
                className='px-3 py-1.5 text-sm bg-background border border-border rounded'
                title='Optional: Set a custom timestamp for historical alerts'
              />

              {/* Submit */}
              <Button
                onClick={handleSubmitManualAlert}
                disabled={submittingManual || !manualPattern.trim()}
                size='sm'
                className='bg-blue-600 hover:bg-blue-700'
              >
                <Send className='w-3 h-3 mr-1' />
                Submit
              </Button>
            </div>
          </CardContent>
        </Card>

        {/* Filter Row for Trade Alerts */}
        <div className='flex items-center gap-4 flex-wrap'>
          {/* Text Filter */}
          <div className='relative w-64'>
            <input
              type='text'
              placeholder='Filter by text (e.g., REV)...'
              value={tradeableSearchText}
              onChange={(e) => setTradeableSearchText(e.target.value)}
              className='px-3 py-2 pr-8 bg-card border border-border rounded-md text-sm w-full'
            />
            {tradeableSearchText && (
              <button
                onClick={() => setTradeableSearchText('')}
                className='absolute right-2 top-1/2 -translate-y-1/2 p-1 hover:bg-muted rounded transition-colors'
                aria-label='Clear search'
              >
                <X className='w-4 h-4 text-muted-foreground hover:text-foreground' />
              </button>
            )}
          </div>

          {/* Profile Dropdown */}
          <div className='flex items-center gap-2'>
            <label className='text-sm text-muted-foreground whitespace-nowrap'>Profile:</label>
            <select
              value={selectedProfile}
              onChange={(e) => setSelectedProfile(e.target.value)}
              className='px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer'
            >
              <option value=''>Auto-detect</option>
              {profiles.map((p) => <option key={p.name} value={p.name}>{p.name}</option>)}
            </select>
          </div>

          {/* Hours Filter */}
          <div className='flex items-center gap-1 rounded-md overflow-hidden border border-border'>
            {([['all', 'All'], ['rth', 'RTH'], ['extended', 'Extended']] as const).map(
              ([value, label]) => (
                <button
                  key={value}
                  onClick={() => setHoursFilter(value)}
                  className={`px-3 py-1.5 text-sm font-medium transition-colors ${
                    hoursFilter === value
                      ? 'bg-primary text-primary-foreground'
                      : 'bg-background text-muted-foreground hover:bg-muted'
                  }`}
                >
                  {label}
                </button>
              ),
            )}
          </div>

          {/* Alert type counts */}
          {tradeableAlerts.length > 0 && (() => {
            const typeCounts: Record<string, number> = {}
            for (const alert of tradeableAlerts) {
              typeCounts[alert.source] = (typeCounts[alert.source] || 0) + 1
            }
            return (
              <div className='ml-auto flex items-center gap-x-4'>
                <span className='text-sm text-white'>Total: {tradeableAlerts.length}</span>
                {Object.entries(typeCounts)
                  .sort(([, a], [, b]) => b - a)
                  .map(([source, count]) => {
                    const info = ALERT_TYPE_MAP[source.toUpperCase()]
                    const icon = info?.icon ?? '📢'
                    return (
                      <span key={source} className={`text-sm ${getAlertTypeColor(source)}`}>
                        {icon} {source}: {count}
                      </span>
                    )
                  })}
              </div>
            )
          })()}
        </div>

        {/* Trade Alerts List */}
        {loading && alerts.length === 0
          ? (
            <Card>
              <CardContent className='flex items-center justify-center h-32'>
                <p className='text-muted-foreground'>Loading alerts...</p>
              </CardContent>
            </Card>
          )
          : filteredTradeableAlerts.length === 0
          ? (
            <Card>
              <CardContent className='flex flex-col items-center justify-center h-32 gap-2'>
                <p className='text-lg text-muted-foreground text-center'>
                  {(() => {
                    const isHistorical = !isGlobalDateToday()
                    if (isHistorical && hasActiveFilters) {
                      return 'No trade alerts from your selected date match your filters'
                    } else if (isHistorical) {
                      return 'No trade alerts from your selected date'
                    } else if (hasActiveFilters) {
                      return 'No trade alerts from today match your filters'
                    } else {
                      return 'There are no trade alerts today.'
                    }
                  })()}
                </p>
                {selectedProfile && (
                  <p className='text-sm text-muted-foreground'>
                    Filtering by profile &ldquo;{selectedProfile}&rdquo;.{' '}
                    <button
                      onClick={() => setSelectedProfile('')}
                      className='text-blue-400 hover:underline'
                    >
                      Switch to Auto-detect
                    </button>
                  </p>
                )}
              </CardContent>
            </Card>
          )
          : (
            <div className='space-y-2'>
              {filteredTradeableAlerts.map((alert) => <AlertCard key={alert.id} alert={alert} />)}
            </div>
          )}
      </div>

      {/* SECTION 2: Level Alerts */}
      <div className='space-y-4 border-t pt-6'>
        <div className='flex items-center justify-between'>
          <h3 className='text-xl font-semibold'>Level Alerts</h3>
          <Button
            variant='outline'
            size='sm'
            onClick={() => setShowLevelAlertsUpload(true)}
            title='Upload Level Alerts CSV'
          >
            <Upload className='w-4 h-4' />
          </Button>
        </div>

        {/* Filter Row for Level Alerts (just search) */}
        <div className='flex items-center gap-4'>
          <div className='relative w-64'>
            <input
              type='text'
              placeholder='Filter by text (e.g., MES)...'
              value={informationalSearchText}
              onChange={(e) => setInformationalSearchText(e.target.value)}
              className='px-3 py-2 pr-8 bg-card border border-border rounded-md text-sm w-full'
            />
            {informationalSearchText && (
              <button
                onClick={() => setInformationalSearchText('')}
                className='absolute right-2 top-1/2 -translate-y-1/2 p-1 hover:bg-muted rounded transition-colors'
                aria-label='Clear search'
              >
                <X className='w-4 h-4 text-muted-foreground hover:text-foreground' />
              </button>
            )}
          </div>
        </div>

        {/* Level Alerts List */}
        {loading && alerts.length === 0
          ? (
            <Card>
              <CardContent className='flex items-center justify-center h-32'>
                <p className='text-muted-foreground'>Loading alerts...</p>
              </CardContent>
            </Card>
          )
          : filteredLevelAlerts.length === 0
          ? (
            <Card>
              <CardContent className='flex flex-col items-center justify-center h-32 gap-2'>
                <p className='text-lg text-muted-foreground text-center'>
                  {informationalSearchText.trim() !== ''
                    ? 'No level alerts match your search'
                    : !isGlobalDateToday()
                    ? 'No level alerts from your selected date'
                    : 'There are no level alerts today.'}
                </p>
              </CardContent>
            </Card>
          )
          : (
            <div className='space-y-2'>
              {filteredLevelAlerts.map((alert) => <AlertCard key={alert.id} alert={alert} />)}
            </div>
          )}
      </div>

      {/* Upload Modals */}
      <UploadModal
        open={showTradeAlertsUpload}
        onOpenChange={setShowTradeAlertsUpload}
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
      <UploadModal
        open={showLevelAlertsUpload}
        onOpenChange={setShowLevelAlertsUpload}
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
