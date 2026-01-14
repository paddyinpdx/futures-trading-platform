import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { AlertCard } from '@/components/alerts/AlertCard'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { useAlertsFiltersStore } from '@/stores/useAlertsFiltersStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { api } from '@/api/client'
import { Info, X, Send, Upload } from 'lucide-react'
import { toast } from 'sonner'
import { UploadModal } from '@/components/common/UploadModal'

// Format date for view title
function formatDateForTitle(dateStr: string): string {
  const today = new Date()
  const todayStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  if (dateStr === todayStr) return 'Today'
  const date = new Date(dateStr + 'T12:00:00')
  return date.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

export function Alerts() {
  const { alerts, loading, fetchAlerts } = useAlertsStore()
  const { currentPrice, globalDate, isGlobalDateToday, setGlobalDate } = useSystemStore()

  // Persisted filter state
  const {
    tradeableSearchText,
    setTradeableSearchText,
    informationalSearchText,
    setInformationalSearchText,
    selectedVersion,
    setSelectedVersion,
  } = useAlertsFiltersStore()

  // Non-persisted state (version data)
  const [indicatorVersions, setIndicatorVersions] = useState<Array<{ indicator_version: string; indicator_settings: string; count: number }>>([])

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

  // Manual alert form state
  const [manualTicker, setManualTicker] = useState('SPX')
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

  // Validate SPX alerts are within regular trading hours (6:30 AM - 1:00 PM PT)
  const validateSpxRth = (ticker: string, localDatetime: string): string | null => {
    if (ticker !== 'SPX' || !localDatetime) {
      return null // No validation needed
    }

    // Parse the local datetime (datetime-local gives us YYYY-MM-DDTHH:MM in local time)
    const date = new Date(localDatetime)
    const hours = date.getHours()
    const minutes = date.getMinutes()
    const totalMinutes = hours * 60 + minutes

    // RTH for SPX: 6:30 AM - 1:00 PM PT (390 - 780 minutes from midnight)
    const rthOpenMinutes = 6 * 60 + 30  // 6:30 AM = 390 minutes
    const rthCloseMinutes = 13 * 60     // 1:00 PM = 780 minutes

    if (totalMinutes < rthOpenMinutes || totalMinutes >= rthCloseMinutes) {
      const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit', hour12: true })
      return `SPX alerts are only valid during regular trading hours (6:30 AM - 1:00 PM PT). Selected time: ${timeStr}`
    }

    return null
  }

  // Fetch alerts when global date changes
  useEffect(() => {
    // Use globalDate for both start and end to get a single day's alerts
    fetchAlerts(globalDate, globalDate)
  }, [fetchAlerts, globalDate])

  useEffect(() => {
    // Fetch indicator versions
    api.getIndicatorVersions('reversals').then((versions) => {
      setIndicatorVersions(versions)
    }).catch((err) => {
      console.error('Failed to fetch indicator versions:', err)
    })
  }, [])

  // Refetch alerts when version changes
  useEffect(() => {
    if (selectedVersion && selectedVersion !== 'all') {
      fetchAlerts(globalDate, globalDate)
    }
  }, [selectedVersion, globalDate, fetchAlerts])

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

    // Validate SPX alerts are within regular trading hours
    const rthError = validateSpxRth(manualTicker, manualTimestamp)
    if (rthError) {
      toast.error(rthError)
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
    } finally {
      setSubmittingManual(false)
    }
  }

  const selectedVersionData = indicatorVersions.find((v) => v.indicator_version === selectedVersion)

  // Split alerts into trade alerts and level alerts
  // Trade alerts: actionable alerts with confidence scores
  // Level alerts: informational proximity alerts (approaching levels, etc.)
  const tradeableAlerts = alerts.filter((alert) =>
    // Include alerts that went through qualification (have raw_score)
    (alert.raw_score != null && alert.raw_score > 0) ||
    // Also include trade alerts with confidence (e.g., REVM alerts submitted outside market hours)
    (alert.confidence != null && alert.confidence > 0 && alert.alert_type === 'trade') ||
    // Include MAC (Moving Average Cross) trade alerts - they don't have confidence scores
    (alert.source === 'MAC' && alert.alert_type === 'trade')
  )
  const levelAlerts = alerts.filter((alert) =>
    alert.alert_type === 'level'
  )

  // Filter tradeable alerts (with all filters)
  const filteredTradeableAlerts = tradeableAlerts.filter((alert) => {
    // Apply search filter
    if (tradeableSearchText) {
      const searchLower = tradeableSearchText.toLowerCase()
      const matchesSearch =
        alert.message?.toLowerCase().includes(searchLower) ||
        alert.ticker?.toLowerCase().includes(searchLower) ||
        alert.source?.toLowerCase().includes(searchLower)
      if (!matchesSearch) return false
    }

    // Apply indicator version filter
    if (selectedVersion && selectedVersion !== 'all' && alert.indicator_version !== selectedVersion) {
      return false
    }

    return true
  })

  // Filter level alerts (only search filter)
  const filteredLevelAlerts = levelAlerts.filter((alert) => {
    // Apply search filter
    if (informationalSearchText) {
      const searchLower = informationalSearchText.toLowerCase()
      const matchesSearch =
        alert.message?.toLowerCase().includes(searchLower) ||
        alert.ticker?.toLowerCase().includes(searchLower) ||
        alert.source?.toLowerCase().includes(searchLower)
      if (!matchesSearch) return false
    }

    return true
  })

  // Determine if filters are active for tradeable alerts
  const hasActiveFilters = tradeableSearchText.trim() !== '' || selectedVersion !== 'all'

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Alerts for {formatDateForTitle(globalDate)}</h2>
      </div>

      {/* SECTION 1: Trade Alerts */}
      <div className="space-y-4">
        <div className="flex items-center justify-between">
          <h3 className="text-xl font-semibold">Trade Alerts</h3>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setShowTradeAlertsUpload(true)}
            title="Upload Trade Alerts CSV"
          >
            <Upload className="w-4 h-4" />
          </Button>
        </div>

        {/* Manual Alert Submission */}
        <Card className="bg-card/50">
          <CardContent className="py-3">
            <div className="flex items-center gap-3 flex-wrap">
              <span className="text-sm font-medium text-muted-foreground whitespace-nowrap">Submit Manual Alert:</span>

              {/* Ticker */}
              <select
                value={manualTicker}
                onChange={(e) => setManualTicker(e.target.value)}
                className="px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer w-20"
              >
                <option value="SPX">SPX</option>
                <option value="MES1!">MES</option>
                <option value="MNQ1!">MNQ</option>
              </select>

              {/* Direction */}
              <div className="flex rounded-md overflow-hidden border border-border">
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
                type="text"
                placeholder="Pattern (e.g., Pin Bar)"
                value={manualPattern}
                onChange={(e) => setManualPattern(e.target.value)}
                className="px-3 py-1.5 text-sm bg-background border border-border rounded w-40"
              />

              {/* Confidence */}
              <div className="flex items-center gap-1">
                <input
                  type="number"
                  min="1"
                  max="100"
                  value={manualConfidence}
                  onChange={(e) => setManualConfidence(parseInt(e.target.value) || 70)}
                  className="px-2 py-1.5 text-sm bg-background border border-border rounded w-16 text-center"
                />
                <span className="text-sm text-muted-foreground">%</span>
              </div>

              {/* Price */}
              <input
                type="number"
                step="0.01"
                placeholder={currentPrice ? currentPrice.toFixed(2) : 'Price'}
                value={manualPrice}
                onChange={(e) => setManualPrice(e.target.value)}
                className="px-3 py-1.5 text-sm bg-background border border-border rounded w-24"
              />

              {/* Timestamp */}
              <input
                type="datetime-local"
                value={manualTimestamp}
                onChange={(e) => setManualTimestamp(e.target.value)}
                className="px-3 py-1.5 text-sm bg-background border border-border rounded"
                title="Optional: Set a custom timestamp for historical alerts"
              />

              {/* Submit */}
              <Button
                onClick={handleSubmitManualAlert}
                disabled={submittingManual || !manualPattern.trim()}
                size="sm"
                className="bg-blue-600 hover:bg-blue-700"
              >
                <Send className="w-3 h-3 mr-1" />
                Submit
              </Button>
            </div>
          </CardContent>
        </Card>

        {/* Filter Row for Trade Alerts */}
        <div className="flex items-center gap-4 flex-wrap">
          {/* Text Filter */}
          <div className="relative w-64">
            <input
              type="text"
              placeholder="Filter by text (e.g., MES)..."
              value={tradeableSearchText}
              onChange={(e) => setTradeableSearchText(e.target.value)}
              className="px-3 py-2 pr-8 bg-card border border-border rounded-md text-sm w-full"
            />
            {tradeableSearchText && (
              <button
                onClick={() => setTradeableSearchText('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 p-1 hover:bg-muted rounded transition-colors"
                aria-label="Clear search"
              >
                <X className="w-4 h-4 text-muted-foreground hover:text-foreground" />
              </button>
            )}
          </div>

          {/* Indicator Version */}
          <div className="flex items-center gap-2">
            <label className="text-sm font-medium text-muted-foreground">Indicator Version:</label>
            <select
              value={selectedVersion}
              onChange={(e) => setSelectedVersion(e.target.value)}
              className="px-3 py-2 bg-card border border-border rounded-md text-sm cursor-pointer min-w-[200px]"
            >
              <option value="all">All Versions</option>
              {indicatorVersions.map((v) => (
                <option key={v.indicator_version} value={v.indicator_version}>
                  {v.indicator_version} ({v.count} alerts)
                </option>
              ))}
            </select>
            {selectedVersion !== 'all' && selectedVersionData && selectedVersionData.indicator_settings && (
              <div className="relative group">
                <span className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-blue-500/20 text-blue-600 text-xs cursor-pointer">
                  <Info className="w-3 h-3" />
                </span>
                <div className="absolute right-0 top-full mt-2 hidden group-hover:block w-96 max-h-64 overflow-auto p-3 bg-blue-600 text-white border-blue-600 rounded shadow-lg text-xs z-50">
                  <div className="font-semibold mb-2">Indicator Settings:</div>
                  <pre className="font-mono whitespace-pre-wrap">
                    {(() => {
                      try {
                        const parsed = JSON.parse(selectedVersionData.indicator_settings)
                        return JSON.stringify(parsed, null, 2)
                      } catch {
                        return selectedVersionData.indicator_settings
                      }
                    })()}
                  </pre>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Trade Alerts List */}
        {loading && alerts.length === 0 ? (
          <Card>
            <CardContent className="flex items-center justify-center h-32">
              <p className="text-muted-foreground">Loading alerts...</p>
            </CardContent>
          </Card>
        ) : filteredTradeableAlerts.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center h-32 gap-2">
              <p className="text-lg text-muted-foreground text-center">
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
            </CardContent>
          </Card>
        ) : (
          <div className="space-y-2">
            {filteredTradeableAlerts.map((alert) => (
              <AlertCard key={alert.id} alert={alert} />
            ))}
          </div>
        )}
      </div>

      {/* SECTION 2: Level Alerts */}
      <div className="space-y-4 border-t pt-6">
        <div className="flex items-center justify-between">
          <h3 className="text-xl font-semibold">Level Alerts</h3>
          <Button
            variant="outline"
            size="sm"
            onClick={() => setShowLevelAlertsUpload(true)}
            title="Upload Level Alerts CSV"
          >
            <Upload className="w-4 h-4" />
          </Button>
        </div>

        {/* Filter Row for Level Alerts (just search) */}
        <div className="flex items-center gap-4">
          <div className="relative w-64">
            <input
              type="text"
              placeholder="Filter by text (e.g., MES)..."
              value={informationalSearchText}
              onChange={(e) => setInformationalSearchText(e.target.value)}
              className="px-3 py-2 pr-8 bg-card border border-border rounded-md text-sm w-full"
            />
            {informationalSearchText && (
              <button
                onClick={() => setInformationalSearchText('')}
                className="absolute right-2 top-1/2 -translate-y-1/2 p-1 hover:bg-muted rounded transition-colors"
                aria-label="Clear search"
              >
                <X className="w-4 h-4 text-muted-foreground hover:text-foreground" />
              </button>
            )}
          </div>
        </div>

        {/* Level Alerts List */}
        {loading && alerts.length === 0 ? (
          <Card>
            <CardContent className="flex items-center justify-center h-32">
              <p className="text-muted-foreground">Loading alerts...</p>
            </CardContent>
          </Card>
        ) : filteredLevelAlerts.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center h-32 gap-2">
              <p className="text-lg text-muted-foreground text-center">
                {informationalSearchText.trim() !== ''
                  ? 'No level alerts match your search'
                  : !isGlobalDateToday()
                  ? 'No level alerts from your selected date'
                  : 'There are no level alerts today.'}
              </p>
            </CardContent>
          </Card>
        ) : (
          <div className="space-y-2">
            {filteredLevelAlerts.map((alert) => (
              <AlertCard key={alert.id} alert={alert} />
            ))}
          </div>
        )}
      </div>

      {/* Upload Modals */}
      <UploadModal
        open={showTradeAlertsUpload}
        onOpenChange={setShowTradeAlertsUpload}
        dataType="trade_alerts"
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
      <UploadModal
        open={showLevelAlertsUpload}
        onOpenChange={setShowLevelAlertsUpload}
        dataType="level_alerts"
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
