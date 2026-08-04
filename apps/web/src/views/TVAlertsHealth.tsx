import { api } from '@/api/client'
import type { CoverageRecord } from '@/api/types'
import { Card, CardContent } from '@/components/ui/card'
import { cn } from '@/lib/utils'
import { useEffect, useState } from 'react'

const TICKERS = ['MNQ', 'MES', 'SPX'] as const
type Ticker = (typeof TICKERS)[number]

type Status = CoverageRecord['status']

const DOT: Record<Status, string> = {
  ok: 'bg-success',
  stale: 'bg-destructive',
  never_seen: 'bg-warning',
  warming_up: 'bg-muted-foreground/70',
  feed_closed: 'bg-muted-foreground/25',
}

const STATUS_LABEL: Record<Status, string> = {
  ok: 'OK',
  stale: 'STALE',
  never_seen: 'not yet seen',
  warming_up: 'warming up',
  feed_closed: 'market closed',
}

const LEGEND: { status: Status; label: string }[] = [
  { status: 'ok', label: 'OK' },
  { status: 'never_seen', label: 'Not yet seen' },
  { status: 'stale', label: 'Stale' },
  { status: 'warming_up', label: 'Warming Up or Disabled' },
  { status: 'feed_closed', label: 'Market closed' },
]

function Legend() {
  return (
    <div className='flex flex-wrap items-center gap-x-5 gap-y-1.5 text-xs'>
      {LEGEND.map((l) => (
        <span key={l.status} className='flex items-center gap-1.5'>
          <span className={cn('inline-block h-2.5 w-2.5 rounded-full', DOT[l.status])} />
          <span className='text-foreground'>{l.label}</span>
        </span>
      ))}
      <span className='flex items-center gap-1.5'>
        <span className='inline-block h-2.5 w-2.5' />
        <span className='text-muted-foreground/60'>blank = N/A</span>
      </span>
    </div>
  )
}

// The "Health check" column: how each alert's liveness is judged.
function healthCheck(r: CoverageRecord): string {
  if (r.attestation === 'scheduled') return `fresh ≤ ${r.max_age_min}m`
  if (r.attestation === 'inherited') return `via ${r.inherits}`
  return 'heartbeat'
}

function formatTf(tf: string): string {
  if (/^\d+$/.test(tf)) {
    const n = parseInt(tf, 10)
    return n < 60 ? `${n}m` : `${n / 60}H`
  }
  return tf
}

function agoFromIso(iso: string | null): string {
  if (!iso) return '—'
  const m = (Date.now() - new Date(iso).getTime()) / 60_000
  if (m < 1) return 'just now'
  if (m < 60) return `${Math.round(m)}m`
  const h = m / 60
  if (h < 48) return `${h.toFixed(1)}h`
  return `${Math.floor(h / 24)}d`
}

// One row per alert; the per-ticker records collapse into status dots.
interface AlertRow {
  alert: string
  description: string
  indicator: string
  chart_tf: string
  check: string
  byTicker: Partial<Record<Ticker, CoverageRecord>>
}

function toRows(records: CoverageRecord[]): AlertRow[] {
  const rows = new Map<string, AlertRow>()
  for (const r of records) {
    let row = rows.get(r.alert)
    if (!row) {
      row = {
        alert: r.alert,
        description: r.description,
        indicator: r.indicator,
        chart_tf: r.chart_tf,
        check: healthCheck(r),
        byTicker: {},
      }
      rows.set(r.alert, row)
    }
    row.byTicker[r.ticker as Ticker] = r
  }
  return [...rows.values()]
}

function NotifyToggle({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <button
      type='button'
      onClick={() => onChange(!checked)}
      title={checked
        ? 'Paging on — click to mute staleness alerts for this ticker'
        : 'Muted — click to page on staleness for this ticker'}
      className={cn(
        'relative inline-flex h-4 w-7 shrink-0 items-center rounded-full transition-colors cursor-pointer',
        checked ? 'bg-success' : 'bg-muted-foreground/40',
      )}
    >
      <span
        className={cn(
          'inline-block h-3 w-3 rounded-full bg-white transition-transform',
          checked ? 'translate-x-[14px]' : 'translate-x-[2px]',
        )}
      />
    </button>
  )
}

// One ticker cell: the status dot with a notify toggle to its right. Blank when the alert
// doesn't cover this ticker. Inherited rows get a toggle too — muting them can't change
// paging (they never page on their own), but it still greys the dot so the operator can
// silence a detector they've disabled.
function TickerCell(
  { rec, onNotify }: {
    rec: CoverageRecord | undefined
    onNotify: (alert: string, ticker: string, notify: boolean) => void
  },
) {
  if (!rec) return <span className='inline-block h-2 w-2' />
  // Muted = "I don't care if this is yellow or red" — so a muted dot drops to the neutral
  // "Warming Up or Disabled" gray regardless of real status. The tooltip keeps the truth.
  const muted = !rec.notify
  return (
    <div className='flex items-center justify-center gap-1.5'>
      <span
        className={cn(
          'inline-block h-2.5 w-2.5 rounded-full',
          muted ? DOT.warming_up : DOT[rec.status],
        )}
        title={`${rec.ticker}: ${STATUS_LABEL[rec.status]}${
          rec.last_seen ? ` · ${agoFromIso(rec.last_seen)} ago` : ''
        }${muted ? ' · muted' : ''}`}
      />
      <NotifyToggle
        checked={rec.notify}
        onChange={(v) => onNotify(rec.alert, rec.ticker, v)}
      />
    </div>
  )
}

export function TVAlertsHealth() {
  const [records, setRecords] = useState<CoverageRecord[] | null>(null)
  const [error, setError] = useState(false)

  useEffect(() => {
    const load = async (silent: boolean) => {
      try {
        const cov = await api.getAlertCoverage(silent)
        setRecords(cov.coverage)
        setError(false)
      } catch {
        setError(true)
      }
    }
    load(false)
    const id = setInterval(() => load(true), 15_000)
    return () => clearInterval(id)
  }, [])

  // notify is per (alert, ticker) — flip just the one record. Optimistic; the 15s poll
  // reconciles if the PUT fails.
  const setNotify = async (alert: string, ticker: string, notify: boolean) => {
    const match = (r: CoverageRecord) => r.alert === alert && r.ticker === ticker
    setRecords((prev) => prev?.map((r) => (match(r) ? { ...r, notify } : r)) ?? prev)
    try {
      await api.setAlertNotify(alert, ticker, notify)
    } catch {
      setRecords((prev) => prev?.map((r) => (match(r) ? { ...r, notify: !notify } : r)) ?? prev)
    }
  }

  const rows = records ? toRows(records) : []
  // Muted alerts don't count as a problem — the operator said they don't care.
  const staleCount = (records ?? []).filter((r) => r.status === 'stale' && r.notify).length

  return (
    <div className='space-y-4 max-w-4xl'>
      <div className='space-y-1'>
        <h2 className='text-lg font-semibold'>TV Alert Coverage</h2>
        <p className='text-muted-foreground text-sm'>
          Every TradingView alert Keryx expects, per ticker. Freshness comes from live arrivals, not
          the data tables, so a backfill can't make a dead alert look alive. A stale alert fires a
          P1 push while its ticker toggle is on; mute a ticker for one you've intentionally disabled
          and its dot greys out — no page, no alarm colour (hover still shows the truth).
        </p>
      </div>

      <Legend />

      {error && (
        <Card>
          <CardContent className='py-4 text-sm text-destructive'>
            Couldn't load coverage.
          </CardContent>
        </Card>
      )}
      {records == null && !error && <p className='text-muted-foreground text-sm'>Loading…</p>}
      {records && staleCount === 0 && !error && (
        <p className='text-success text-sm'>All expected alerts are arriving.</p>
      )}

      {records && (
        <Card>
          <CardContent className='py-3 overflow-x-auto'>
            <table className='w-full text-sm'>
              <thead>
                <tr className='text-muted-foreground text-xs uppercase tracking-wider'>
                  <th className='text-left font-medium py-1 pr-3'>Alert</th>
                  <th className='text-left font-medium py-1 pr-3'>Description</th>
                  <th className='text-left font-medium py-1 pr-3'>Indicator Filename</th>
                  <th className='text-left font-medium py-1 pr-3'>Chart TF</th>
                  <th className='text-left font-medium py-1 pr-4'>Health Check</th>
                  {TICKERS.map((t) => (
                    <th key={t} className='font-medium py-1 px-2 text-center'>{t}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr key={row.alert} className='border-t border-border/40'>
                    <td className='py-1.5 pr-3 font-medium whitespace-nowrap'>{row.alert}</td>
                    <td className='py-1.5 pr-3 text-muted-foreground'>{row.description}</td>
                    <td className='py-1.5 pr-3 text-muted-foreground/70 font-mono text-xs'>
                      {row.indicator}
                    </td>
                    <td className='py-1.5 pr-3 tabular-nums'>{formatTf(row.chart_tf)}</td>
                    <td className='py-1.5 pr-4 text-muted-foreground text-xs whitespace-nowrap'>
                      {row.check}
                    </td>
                    {TICKERS.map((t) => (
                      <td key={t} className='py-1.5 px-2 text-center'>
                        <TickerCell rec={row.byTicker[t]} onNotify={setNotify} />
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </CardContent>
        </Card>
      )}
    </div>
  )
}
