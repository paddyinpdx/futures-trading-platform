import { api } from '@/api/client'
import type { AlertsHealth, DataHealthCheck, DirectionalState, Level } from '@/api/types'
import { Card, CardContent } from '@/components/ui/card'
import { Loader2 } from 'lucide-react'
import { useEffect, useState } from 'react'

// Sources that feed the confluence engine, split by cadence.
const STATIC_SOURCES = ['KDL', 'VPL'] as const
const DYNAMIC_SOURCES = ['MA', 'RVW', '2DVW'] as const
const ALL_SOURCES = [...STATIC_SOURCES, ...DYNAMIC_SOURCES]
const SOURCE_LABEL: Record<string, string> = {
  KDL: 'Key Daily Levels',
  VPL: 'Volume Profile (POC/VAH/VAL)',
  MA: 'Moving Averages',
  RVW: 'Rolling VWAP',
  '2DVW': '2-Day VWAP',
}

function statusColor(status: string | undefined): string {
  if (status === 'ok') return 'bg-green-500'
  if (status === 'warning') return 'bg-amber-500'
  return 'bg-red-500'
}

function ageLabel(iso: string | null): string {
  if (!iso) return 'never'
  const mins = Math.round((Date.now() - new Date(iso).getTime()) / 60000)
  if (mins < 1) return 'just now'
  if (mins < 60) return `${mins}m ago`
  const hrs = Math.round(mins / 60)
  return `${hrs}h ago`
}

function HealthRow({ source, check }: { source: string; check: DataHealthCheck | undefined }) {
  const missing = (check as { missing?: string[] } | undefined)?.missing ?? []
  const stale = (check as { stale?: string[] } | undefined)?.stale ?? []
  const staleMin = check?.stale_minutes
  return (
    <div className='flex items-center justify-between gap-4 py-1.5'>
      <div className='flex items-center gap-2'>
        <span className={`h-2.5 w-2.5 rounded-full ${statusColor(check?.status)}`} />
        <span className='text-sm'>{SOURCE_LABEL[source] ?? source}</span>
        <span className='text-xs text-muted-foreground'>{source}</span>
      </div>
      <div className='text-xs text-muted-foreground font-mono'>
        {missing.length > 0 && <span className='text-red-400'>missing {missing.length}</span>}
        {stale.length > 0 && (
          <span className='text-amber-400'>
            stale {stale.length}
            {staleMin ? ` (${staleMin}m)` : ''}
          </span>
        )}
        {missing.length === 0 && stale.length === 0 && <span>ok</span>}
      </div>
    </div>
  )
}

function dirGlyph(d: string | null): string {
  return d === 'bull' ? '🐂 bull' : d === 'bear' ? '🐻 bear' : d === 'none' ? '— none' : '⚪ —'
}

export function Levels() {
  const [health, setHealth] = useState<AlertsHealth | null>(null)
  const [levels, setLevels] = useState<Level[]>([])
  const [directional, setDirectional] = useState<DirectionalState[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    const load = async () => {
      setLoading(true)
      try {
        const h = await api.getAlertsQualDataAvailability(true)
        if (cancelled) return
        setHealth(h)
        const ticker = h.position_ticker
        const [lv, dir] = await Promise.all([
          api.getLevels(ticker).catch(() => [] as Level[]),
          api.getDirectionalStates(ticker).catch(() => [] as DirectionalState[]),
        ])
        if (cancelled) return
        setLevels(lv)
        setDirectional(dir)
      } catch (e) {
        console.error('Failed to load levels view:', e)
      } finally {
        if (!cancelled) setLoading(false)
      }
    }
    load()
    return () => {
      cancelled = true
    }
  }, [])

  if (loading) {
    return (
      <div className='flex items-center justify-center py-16 text-muted-foreground'>
        <Loader2 className='h-5 w-5 animate-spin mr-2' /> Loading levels…
      </div>
    )
  }

  const bySource = (src: string) =>
    levels.filter((l) => l.source === src).sort((a, b) => b.price - a.price)

  return (
    <div className='max-w-3xl space-y-4'>
      <Card>
        <CardContent className='pt-4'>
          <div className='flex items-center justify-between mb-2'>
            <h2 className='text-sm font-semibold uppercase tracking-wide'>Level Data Health</h2>
            <span className='text-xs text-muted-foreground'>{health?.position_ticker}</span>
          </div>
          <div className='divide-y divide-border/40'>
            {ALL_SOURCES.map((src) => (
              <HealthRow key={src} source={src} check={health?.levels?.[src]} />
            ))}
          </div>
          <div className='mt-3 pt-3 border-t border-border/40'>
            <div className='text-xs uppercase tracking-wide text-muted-foreground mb-1'>
              Directional overlays
            </div>
            {directional.map((d) => (
              <div key={d.source} className='flex items-center justify-between py-1 text-sm'>
                <span className='flex items-center gap-2'>
                  <span
                    className={`h-2.5 w-2.5 rounded-full ${
                      d.direction ? 'bg-green-500' : 'bg-red-500'
                    }`}
                  />
                  {d.source}
                </span>
                <span className='font-mono text-xs'>
                  {dirGlyph(d.direction)} · {ageLabel(d.created_at)}
                </span>
              </div>
            ))}
            {directional.length === 0 && (
              <div className='text-xs text-muted-foreground'>
                No directional overlays received yet.
              </div>
            )}
          </div>
        </CardContent>
      </Card>

      <Card>
        <CardContent className='pt-4'>
          <h2 className='text-sm font-semibold uppercase tracking-wide mb-2'>Levels</h2>
          {ALL_SOURCES.map((src) => {
            const rows = bySource(src)
            if (rows.length === 0) return null
            return (
              <div key={src} className='mb-3'>
                <div className='text-xs uppercase tracking-wide text-muted-foreground mb-1'>
                  {SOURCE_LABEL[src] ?? src}
                </div>
                <div className='divide-y divide-border/30'>
                  {rows.map((l) => (
                    <div
                      key={`${src}-${l.name}`}
                      className='flex items-center justify-between py-1 text-sm'
                    >
                      <span>{l.icons} {l.display_name ?? l.name}</span>
                      <span className='font-mono'>{l.price.toFixed(2)}</span>
                    </div>
                  ))}
                </div>
              </div>
            )
          })}
          {levels.length === 0 && (
            <div className='text-xs text-muted-foreground'>No levels stored for this ticker.</div>
          )}
        </CardContent>
      </Card>
    </div>
  )
}
