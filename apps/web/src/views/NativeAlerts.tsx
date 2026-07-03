import { AlertCard } from '@/components/alerts/AlertCard'
import { ConfluencesTab } from '@/components/native/ConfluencesTab'
import { ScenariosTab } from '@/components/native/ScenariosTab'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { useNativeAlertsStore } from '@/stores/useNativeAlertsStore'
import { useSystemStore } from '@/stores/useSystemStore'
import { ChevronLeft, Settings, X } from 'lucide-react'
import { useEffect, useMemo, useState } from 'react'

type View = 'feed' | 'confluences' | 'scenarios'
type Hours = 'all' | 'rth' | 'extended'

function Feed() {
  const { alerts, loading, fetchNativeAlerts } = useNativeAlertsStore()
  const { globalDate, isGlobalDateToday } = useSystemStore()
  const [search, setSearch] = useState('')
  const [hours, setHours] = useState<Hours>('all')

  useEffect(() => {
    fetchNativeAlerts(globalDate, globalDate, hours)
  }, [fetchNativeAlerts, globalDate, hours])

  const filtered = useMemo(() => {
    const q = search.trim().toLowerCase()
    if (!q) return alerts
    return alerts.filter((a) =>
      a.message?.toLowerCase().includes(q)
      || a.ticker?.toLowerCase().includes(q)
      || a.source?.toLowerCase().includes(q)
    )
  }, [alerts, search])

  return (
    <div className='space-y-4'>
      <div className='flex flex-wrap items-center gap-4'>
        <div className='relative w-44'>
          <input
            type='text'
            placeholder='Filter by text...'
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className='w-full rounded-md border border-border bg-card px-3 py-2 pr-8 text-sm'
          />
          {search && (
            <button
              onClick={() => setSearch('')}
              className='absolute right-2 top-1/2 -translate-y-1/2 rounded p-1 hover:bg-muted'
              aria-label='Clear search'
            >
              <X className='h-4 w-4 text-muted-foreground' />
            </button>
          )}
        </div>

        <div className='flex items-center gap-1 overflow-hidden rounded-md border border-border'>
          {(['all', 'rth', 'extended'] as const).map((v) => (
            <button
              key={v}
              onClick={() => setHours(v)}
              className={`px-3 py-1.5 text-sm font-medium transition-colors ${
                hours === v
                  ? 'bg-primary text-primary-foreground'
                  : 'bg-background text-muted-foreground hover:bg-muted'
              }`}
            >
              {v === 'all' ? 'All' : v === 'rth' ? 'RTH' : 'Extended'}
            </button>
          ))}
        </div>

        {alerts.length > 0 && (
          <span className='ml-auto text-sm text-muted-foreground'>Total: {alerts.length}</span>
        )}
      </div>

      {loading && alerts.length === 0
        ? (
          <Card>
            <CardContent className='flex h-32 items-center justify-center'>
              <p className='text-muted-foreground'>Loading native alerts...</p>
            </CardContent>
          </Card>
        )
        : filtered.length === 0
        ? (
          <Card>
            <CardContent className='flex h-32 items-center justify-center'>
              <p className='text-center text-muted-foreground'>
                {isGlobalDateToday()
                  ? 'No native alerts today. Confluence and scenario detectors post here when they fire.'
                  : 'No native alerts on the selected date.'}
              </p>
            </CardContent>
          </Card>
        )
        : (
          <div className='space-y-2'>
            {filtered.map((a) => <AlertCard key={a.id} alert={a} />)}
          </div>
        )}
    </div>
  )
}

export function NativeAlerts() {
  const [view, setView] = useState<View>('feed')

  return (
    <div className='space-y-6'>
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Native Trade Alerts</h2>
        {view === 'feed' && (
          <div className='flex items-center gap-2'>
            <Button variant='outline' size='sm' onClick={() => setView('confluences')}>
              <Settings className='mr-1.5 h-4 w-4' /> Confluences
            </Button>
            <Button variant='outline' size='sm' onClick={() => setView('scenarios')}>
              <Settings className='mr-1.5 h-4 w-4' /> Scenarios
            </Button>
          </div>
        )}
      </div>

      {view !== 'feed' && (
        <button
          onClick={() => setView('feed')}
          className='flex items-center gap-1 text-sm text-muted-foreground hover:text-foreground'
        >
          <ChevronLeft className='h-4 w-4' /> Back to feed
        </button>
      )}

      {view === 'feed' && <Feed />}
      {view === 'confluences' && <ConfluencesTab />}
      {view === 'scenarios' && <ScenariosTab />}
    </div>
  )
}
