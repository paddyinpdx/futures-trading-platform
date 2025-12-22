import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { AlertCard } from '@/components/alerts/AlertCard'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { api } from '@/api/client'
import { Info } from 'lucide-react'

export function Alerts() {
  const { alerts, loading, dateRange, fetchAlerts } = useAlertsStore()
  // Separate search states for each section
  const [tradeableSearchText, setTradeableSearchText] = useState('')
  const [informationalSearchText, setInformationalSearchText] = useState('')
  const [startDate, setStartDate] = useState('')
  const [endDate, setEndDate] = useState('')
  const [indicatorVersions, setIndicatorVersions] = useState<Array<{ indicator_version: string; indicator_settings: string; count: number }>>([])
  const [selectedVersion, setSelectedVersion] = useState<string>('all')
  const [minConfidence, setMinConfidence] = useState<number>(0)
  const [selectedDirections, setSelectedDirections] = useState<string[]>(['bullish', 'bearish'])

  useEffect(() => {
    fetchAlerts()
  }, [fetchAlerts])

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
      fetchAlerts(startDate || undefined, endDate || undefined)
    }
  }, [selectedVersion])

  const hasDateRange = dateRange !== null

  const handleLoadDateRange = () => {
    if (startDate && endDate) {
      fetchAlerts(startDate, endDate)
    }
  }

  const handleClearDateRange = () => {
    setStartDate('')
    setEndDate('')
    fetchAlerts() // Resets to today's alerts
  }

  const handleDirectionToggle = (direction: string) => {
    if (selectedDirections.includes(direction)) {
      setSelectedDirections(selectedDirections.filter((d) => d !== direction))
    } else {
      setSelectedDirections([...selectedDirections, direction])
    }
  }

  const selectedVersionData = indicatorVersions.find((v) => v.indicator_version === selectedVersion)

  // Split alerts into two groups: with confidence > 0 (tradeable) and others (informational)
  const tradeableAlerts = alerts.filter((alert) => alert.confidence != null && alert.confidence > 0)
  const informationalAlerts = alerts.filter((alert) => alert.confidence == null || alert.confidence === 0)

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

    // Apply min confidence filter
    if (minConfidence > 0 && (alert.confidence || 0) < minConfidence) {
      return false
    }

    // Apply direction filter
    if (selectedDirections.length > 0 && alert.direction && !selectedDirections.includes(alert.direction)) {
      return false
    }

    return true
  })

  // Filter informational alerts (only search filter)
  const filteredInformationalAlerts = informationalAlerts.filter((alert) => {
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
  const hasActiveFilters = tradeableSearchText.trim() !== '' || minConfidence > 0 || selectedDirections.length < 2 || selectedVersion !== 'all'

  return (
    <div className="space-y-6">
      {/* Header with Date Range Controls */}
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Alerts</h2>

        {/* Historical Alerts Date Range */}
        <div className="flex items-center gap-3">
          <span className="text-sm font-medium text-muted-foreground">Historical Alerts:</span>
          <input
            type="date"
            value={startDate}
            onChange={(e) => setStartDate(e.target.value)}
            placeholder="From"
            className="px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer w-40"
            style={{ colorScheme: 'dark' }}
          />
          <span className="text-sm text-muted-foreground">to</span>
          <input
            type="date"
            value={endDate}
            onChange={(e) => setEndDate(e.target.value)}
            placeholder="To"
            className="px-3 py-1.5 text-sm bg-card border border-border rounded cursor-pointer w-40"
            style={{ colorScheme: 'dark' }}
          />
          <button
            onClick={handleLoadDateRange}
            disabled={!startDate || !endDate}
            className="px-3 py-1.5 text-sm bg-primary text-primary-foreground rounded hover:bg-primary/90 disabled:opacity-50 disabled:cursor-not-allowed transition-colors"
          >
            Load
          </button>
          {(startDate || endDate) && (
            <button
              onClick={handleClearDateRange}
              className="px-3 py-1.5 text-sm bg-card border border-border rounded hover:bg-muted transition-colors"
            >
              Clear
            </button>
          )}
        </div>
      </div>

      {/* SECTION 1: Trade Trigger Alerts */}
      <div className="space-y-4">
        <h3 className="text-xl font-semibold">
          {hasDateRange ? 'Historical' : "Today's"} Trade Trigger Alerts
        </h3>

        {/* Filter Row for Trade Trigger Alerts */}
        <div className="flex items-center gap-4 flex-wrap">
          {/* Text Filter */}
          <input
            type="text"
            placeholder="Filter by text (e.g., MES)..."
            value={tradeableSearchText}
            onChange={(e) => setTradeableSearchText(e.target.value)}
            className="px-3 py-2 bg-card border border-border rounded-md text-sm w-64"
          />

          {/* Direction Filter */}
          <div className="flex items-center gap-2 px-3 py-2 bg-muted/30 rounded-md">
            <label
              className="flex items-center gap-2 cursor-pointer hover:text-primary transition-colors"
              onClick={() => handleDirectionToggle('bullish')}
            >
              <input
                type="checkbox"
                checked={selectedDirections.includes('bullish')}
                onChange={() => {}}
                className="w-4 h-4 rounded border-border"
              />
              <span className="flex items-center gap-1.5">
                <span className="text-sm">Bull</span>
                <span className="px-2 py-0.5 rounded-full bg-green-500/20 text-green-600 text-xs font-medium">🐂</span>
              </span>
            </label>
            <label
              className="flex items-center gap-2 cursor-pointer hover:text-primary transition-colors"
              onClick={() => handleDirectionToggle('bearish')}
            >
              <input
                type="checkbox"
                checked={selectedDirections.includes('bearish')}
                onChange={() => {}}
                className="w-4 h-4 rounded border-border"
              />
              <span className="flex items-center gap-1.5">
                <span className="text-sm">Bear</span>
                <span className="px-2 py-0.5 rounded-full bg-red-500/20 text-red-600 text-xs font-medium">🐻</span>
              </span>
            </label>
          </div>

          {/* Min Confidence */}
          <div className="flex items-center gap-2">
            <label className="text-sm font-medium text-muted-foreground">Min Confidence:</label>
            <input
              type="number"
              min="0"
              max="100"
              step="1"
              value={minConfidence}
              onChange={(e) => setMinConfidence(parseInt(e.target.value) || 0)}
              className="px-3 py-2 bg-card border border-border rounded-md text-sm w-20"
            />
            <span className="text-sm text-muted-foreground">%</span>
            <div className="relative group">
              <span className="inline-flex items-center justify-center w-4 h-4 rounded-full bg-blue-500/20 text-blue-600 text-xs cursor-pointer">
                <Info className="w-3 h-3" />
              </span>
              <div className="absolute left-0 bottom-full mb-2 hidden group-hover:block w-64 p-3 bg-blue-600 text-white border-blue-600 rounded shadow-lg text-xs z-50">
                This is the raw confidence from the indicator, not the final confidence used for trade decisions as modified by the Signal Qualifier.
              </div>
            </div>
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

        {/* Trade Trigger Alerts List */}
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
                  if (hasDateRange && hasActiveFilters) {
                    return 'No trade trigger alerts from your selected date range match your filters'
                  } else if (hasDateRange) {
                    return 'No trade trigger alerts from your selected date range'
                  } else if (hasActiveFilters) {
                    return 'No trade trigger alerts from today match your filters'
                  } else {
                    return 'There are no trade trigger alerts (yet) today.'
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

      {/* SECTION 2: Other Alerts */}
      <div className="space-y-4 border-t pt-6">
        <h3 className="text-xl font-semibold">
          {hasDateRange ? 'Historical' : "Today's"} Other Alerts
        </h3>

        {/* Filter Row for Other Alerts (just search) */}
        <div className="flex items-center gap-4">
          <input
            type="text"
            placeholder="Filter by text (e.g., MES)..."
            value={informationalSearchText}
            onChange={(e) => setInformationalSearchText(e.target.value)}
            className="px-3 py-2 bg-card border border-border rounded-md text-sm w-64"
          />
        </div>

        {/* Other Alerts List */}
        {loading && alerts.length === 0 ? (
          <Card>
            <CardContent className="flex items-center justify-center h-32">
              <p className="text-muted-foreground">Loading alerts...</p>
            </CardContent>
          </Card>
        ) : filteredInformationalAlerts.length === 0 ? (
          <Card>
            <CardContent className="flex flex-col items-center justify-center h-32 gap-2">
              <p className="text-lg text-muted-foreground text-center">
                {informationalSearchText.trim() !== ''
                  ? 'No other alerts match your search'
                  : hasDateRange
                  ? 'No other alerts from your selected date range'
                  : 'There are no other alerts (yet) today.'}
              </p>
            </CardContent>
          </Card>
        ) : (
          <div className="space-y-2">
            {filteredInformationalAlerts.map((alert) => (
              <AlertCard key={alert.id} alert={alert} />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
