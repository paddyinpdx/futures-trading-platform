import { api } from '@/api/client'
import type { CoverageRecord } from '@/api/types'
import { Card, CardContent } from '@/components/ui/card'
import { cn } from '@/lib/utils'
import { useEffect, useState } from 'react'

const SOURCE_LABELS: Record<string, string> = {
  RVW: 'Rolling VWAP',
  VPL: 'Volume Profile',
  '2DVW': '2-Day VWAP',
  RSIDIR: 'Adaptive RSI (overlay)',
  TRCDIR: 'Trend Regime (overlay)',
  MA: 'Moving Averages',
  KDL: 'Key Daily Levels',
  FVGNEW: 'FVG Zones',
}

const STATUS_META: Record<
  CoverageRecord['coverage_status'],
  { label: string; dot: string; text: string }
> = {
  ok: { label: 'OK', dot: 'bg-success', text: 'text-success' },
  stale: { label: 'STALE', dot: 'bg-destructive', text: 'text-destructive' },
  never_seen: {
    label: 'Not yet seen',
    dot: 'bg-muted-foreground/40',
    text: 'text-muted-foreground',
  },
  feed_closed: {
    label: 'Market closed',
    dot: 'bg-muted-foreground/30',
    text: 'text-muted-foreground/70',
  },
}

function ageLabel(rec: CoverageRecord): string {
  if (rec.age_min == null) return '—'
  const m = rec.age_min
  if (m < 1) return 'just now'
  if (m < 60) return `${Math.round(m)}m ago`
  const h = m / 60
  if (h < 48) return `${h.toFixed(1)}h ago`
  return `${Math.floor(h / 24)}d ago`
}

function thresholdLabel(maxAgeMin: number): string {
  if (maxAgeMin < 60) return `${maxAgeMin}m`
  if (maxAgeMin < 1440) return `${Math.round(maxAgeMin / 60)}h`
  return `${Math.round(maxAgeMin / 1440)}d`
}

function CoverageRow({ rec }: { rec: CoverageRecord }) {
  const meta = STATUS_META[rec.coverage_status]
  return (
    <div className='grid grid-cols-[1fr_auto_auto_auto] items-center gap-3 py-1.5 text-sm'>
      <div className='flex items-center gap-2 min-w-0'>
        <span className={cn('h-2 w-2 rounded-full shrink-0', meta.dot)} />
        <span className='truncate'>
          {SOURCE_LABELS[rec.source] ?? rec.source}
          <span className='text-muted-foreground/60 ml-1.5 text-xs'>
            {rec.source}
            {rec.tf && rec.tf !== 'unknown' ? ` · ${rec.tf}m` : ''}
          </span>
        </span>
      </div>
      <span className={cn('text-xs font-medium', meta.text)}>{meta.label}</span>
      <span className='text-muted-foreground text-xs tabular-nums w-20 text-right'>
        {ageLabel(rec)}
      </span>
      <span className='text-muted-foreground/50 text-xs tabular-nums w-16 text-right'>
        ≤ {thresholdLabel(rec.max_age_min)}
      </span>
    </div>
  )
}

export function TVAlertsHealth() {
  const [records, setRecords] = useState<CoverageRecord[] | null>(null)
  const [error, setError] = useState(false)

  useEffect(() => {
    const load = async (silent: boolean) => {
      try {
        const res = await api.getAlertCoverage(silent)
        setRecords(res.coverage)
        setError(false)
      } catch {
        setError(true)
      }
    }

    load(false)
    const id = setInterval(() => load(true), 15_000)
    return () => clearInterval(id)
  }, [])

  const tickers = [...new Set((records ?? []).map((r) => r.ticker))].sort()
  const staleCount = (records ?? []).filter((r) => r.coverage_status === 'stale').length

  return (
    <div className='space-y-4 max-w-3xl'>
      <div className='space-y-1'>
        <h2 className='text-lg font-semibold'>TV Alert Coverage</h2>
        <p className='text-muted-foreground text-sm'>
          Which TradingView alert feeds are arriving, per ticker. Advisory only — this never pages.
          Freshness comes from live arrivals, not the levels table, so a backfill can't make a dead
          feed look alive.{' '}
          <span className='text-muted-foreground/70'>
            <span className='text-destructive'>STALE</span> is the only status worth acting on;{' '}
            <span className='text-muted-foreground'>Not yet seen</span>{' '}
            means a slow feed hasn't fired since the last deploy, and{' '}
            <span className='text-muted-foreground'>
              Market closed
            </span>{' '}
            means the session is shut.
          </span>
        </p>
      </div>

      {error && (
        <Card>
          <CardContent className='py-4 text-sm text-destructive'>
            Couldn't load coverage.
          </CardContent>
        </Card>
      )}

      {records && staleCount === 0 && !error && (
        <p className='text-success text-sm'>All expected feeds are arriving.</p>
      )}

      {records == null && !error && <p className='text-muted-foreground text-sm'>Loading…</p>}

      {tickers.map((ticker) => (
        <Card key={ticker}>
          <CardContent className='py-3'>
            <div className='text-muted-foreground text-xs font-medium uppercase tracking-wider mb-1'>
              {ticker}
            </div>
            {(records ?? [])
              .filter((r) => r.ticker === ticker)
              .sort((a, b) => a.source.localeCompare(b.source))
              .map((r) => <CoverageRow key={`${r.ticker}-${r.source}`} rec={r} />)}
          </CardContent>
        </Card>
      ))}
    </div>
  )
}
