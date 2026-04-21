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
import { Upload, X } from 'lucide-react'
import { useEffect, useMemo, useRef, useState } from 'react'

export function Alerts() {
  const { alerts, loading, fetchAlerts, sourceFilter } = useAlertsStore()
  const { globalDate, isGlobalDateToday, setGlobalDate } = useSystemStore()
  const { excludeBacktest, backtestRunId } = usePositionsStore()

  const {
    tradeableSearchText,
    setTradeableSearchText,
    selectedProfile,
    setSelectedProfile,
    hoursFilter,
    setHoursFilter,
    showDisabledTypes,
    setShowDisabledTypes,
  } = useAlertsFiltersStore()

  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const defaultProfileSet = useRef(false)

  const [showTradeAlertsUpload, setShowTradeAlertsUpload] = useState(false)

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

  const tradeableAlerts = alerts.filter((alert) => alert.alert_type === 'trade')

  // Determine disabled alert sources from the effective profile
  const disabledSources = useMemo(() => {
    const profileName = selectedProfile || profiles.find((p) => p.is_active)?.name
    const profile = profiles.find((p) => p.name === profileName)
    if (!profile) return new Set<string>()

    const SOURCE_TO_CONFIG_KEY: Record<string, string> = {
      FVGREV: 'fvgrev',
      BBREV_CROSS: 'bbrev',
      PWR: 'pwr',
    }

    const disabled = new Set<string>()
    const alertTypes = profile.settings.qualification?.alert_types
    if (!alertTypes) return disabled

    for (const [source, configKey] of Object.entries(SOURCE_TO_CONFIG_KEY)) {
      const config = alertTypes[configKey as keyof typeof alertTypes]
      const isEnabled = typeof config === 'boolean' ? config : config?.enabled
      if (!isEnabled) disabled.add(source)
    }
    return disabled
  }, [profiles, selectedProfile])

  const filteredTradeableAlerts = tradeableAlerts.filter((alert) => {
    if (!showDisabledTypes && disabledSources.has(alert.source ?? '')) return false

    if (tradeableSearchText) {
      const searchLower = tradeableSearchText.toLowerCase()
      const matchesSearch = alert.message?.toLowerCase().includes(searchLower)
        || alert.ticker?.toLowerCase().includes(searchLower)
        || alert.source?.toLowerCase().includes(searchLower)
      if (!matchesSearch) return false
    }

    return true
  })

  const hasActiveFilters = tradeableSearchText.trim() !== ''

  return (
    <div className='space-y-6'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Trade Alerts for {formatDateForTitle(globalDate)}</h2>
        <Button
          variant='outline'
          size='sm'
          onClick={() => setShowTradeAlertsUpload(true)}
          title='Upload CSV (auto-detects type)'
        >
          <Upload className='w-4 h-4' />
        </Button>
      </div>

      <div className='space-y-4'>
        {/* Filter Row for Trade Alerts */}
        <div className='flex items-center gap-4 flex-wrap'>
          {/* Text Filter */}
          <div className='relative w-44'>
            <input
              type='text'
              placeholder='Filter by text...'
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

          <label className='flex items-center gap-1.5 cursor-pointer'>
            <input
              type='checkbox'
              checked={showDisabledTypes}
              onChange={(e) => setShowDisabledTypes(e.target.checked)}
              className='w-3.5 h-3.5 rounded'
            />
            <span className='text-sm text-muted-foreground whitespace-nowrap'>
              Show Disabled Alert Types
            </span>
          </label>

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

      {/* Upload Modal */}
      <UploadModal
        open={showTradeAlertsUpload}
        onOpenChange={setShowTradeAlertsUpload}
        onSuccess={(dateRange) => {
          // Set the date picker to the start of the uploaded range
          setGlobalDate(dateRange.start)
        }}
      />
    </div>
  )
}
