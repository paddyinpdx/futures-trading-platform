import { api } from '@/api/client'
import type {
  AssessmentFactor,
  AssessmentReport,
  Direction,
  FactorGroup,
  FactorState,
  InstrumentAssessment,
  LeanVerdict,
} from '@/api/types'
import { getTradingDate } from '@/utils/tradingDate'
import { AlertTriangle, ChevronDown, ChevronRight, ChevronUp, Eye, EyeOff } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'

const GROUP_META: { group: FactorGroup; label: string; ask: string }[] = [
  { group: 'setup', label: 'Setup', ask: 'Is there a setup?' },
  { group: 'timing', label: 'Timing', ask: 'Is now the moment?' },
  { group: 'agreement', label: 'Agreement', ask: 'Does anything else agree?' },
]

const STATE_DOT: Record<FactorState, string> = {
  pos: 'bg-green-500 shadow-[0_0_8px_rgba(63,185,80,0.6)]',
  warn: 'bg-amber-500 shadow-[0_0_8px_rgba(217,160,33,0.6)]',
  neg: 'bg-red-500 shadow-[0_0_8px_rgba(240,82,74,0.6)]',
}
const STATE_TEXT: Record<FactorState, string> = {
  pos: 'text-green-500',
  warn: 'text-amber-500',
  neg: 'text-red-500',
}
const LEAN_BADGE: Record<LeanVerdict, string> = {
  'TAKE': 'bg-green-500/15 text-green-500 ring-1 ring-inset ring-green-500/40',
  'WAIT-FOR': 'bg-amber-500/15 text-amber-500 ring-1 ring-inset ring-amber-500/40',
  'PASS': 'bg-red-500/15 text-red-500 ring-1 ring-inset ring-red-500/40',
}

function fmtSpot(spot: number | null): string {
  if (spot === null || spot === undefined) return '—'
  return spot.toLocaleString(undefined, { maximumFractionDigits: 2 })
}

function fmtWhen(report: AssessmentReport): string {
  const iso = report.is_historical ? report.at : report.generated_at
  if (!iso) return ''
  const d = new Date(iso)
  const t = d.toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit', hour12: false })
  if (report.is_historical) {
    const day = d.toLocaleDateString('en-CA')
    return `${day} · ${t} PT`
  }
  return `now · ${t} PT · forming 5m bar`
}

function DirectionSeg(
  { label, value, onChange }: {
    label: string
    value: Direction
    onChange: (d: Direction) => void
  },
) {
  return (
    <div className='flex flex-col gap-1.5'>
      <span className='text-[10.5px] uppercase tracking-[0.14em] text-muted-foreground'>
        {label}
      </span>
      <div className='inline-flex rounded-md border border-border bg-background p-0.5'>
        {(['long', 'short'] as const).map((d) => (
          <button
            key={d}
            type='button'
            onClick={() => onChange(d)}
            aria-pressed={value === d}
            className={`rounded px-4 py-1.5 text-[12.5px] capitalize transition-colors ${
              value === d
                ? 'bg-blue-600 font-semibold text-white'
                : 'text-muted-foreground hover:text-foreground'
            }`}
          >
            {d}
          </button>
        ))}
      </div>
    </div>
  )
}

function LeanCard({ inst, when }: { inst: InstrumentAssessment; when: string }) {
  return (
    <div className='rounded-xl border border-border bg-card p-4'>
      <div className='flex flex-wrap items-baseline justify-between gap-2'>
        <div className='text-[15px] font-bold tracking-[0.06em]'>
          {inst.ticker} <span className='text-blue-500'>{inst.direction.toUpperCase()}</span>
        </div>
        <div className='text-[13px] tabular-nums'>
          <span className='text-muted-foreground'>spot ·</span> {fmtSpot(inst.spot)}
        </div>
      </div>
      <div className='mt-1 text-[11.5px] text-muted-foreground'>{when}</div>
      <div className='mt-3 rounded-lg border border-border bg-background p-3'>
        <div className='flex items-center gap-2.5'>
          <span
            className={`rounded-md px-2.5 py-1 text-[13px] font-bold tracking-[0.06em] ${
              LEAN_BADGE[inst.lean.verdict]
            }`}
          >
            {inst.lean.verdict}
          </span>
          <span className='text-[11px] uppercase tracking-[0.1em] text-muted-foreground'>
            {inst.lean.confidence}
          </span>
        </div>
        <p className='mt-2.5 font-sans text-[13px] italic leading-relaxed'>{inst.lean.rationale}</p>
      </div>
    </div>
  )
}

function FactorCell({ factor, off }: { factor: AssessmentFactor | undefined; off: boolean }) {
  if (!factor) {
    return <td className='border-b border-border px-3.5 py-2.5 text-muted-foreground'>—</td>
  }
  return (
    <td className={`border-b border-border px-3.5 py-2.5 align-top ${off ? 'opacity-35' : ''}`}>
      <div className='flex items-center gap-2'>
        <span className={`h-2 w-2 flex-none rounded-full ${STATE_DOT[factor.state]}`} />
        <span>
          <span className={`text-[13px] font-semibold ${STATE_TEXT[factor.state]}`}>
            {factor.verdict}
          </span>{' '}
          <span className='text-[12.5px] tabular-nums text-muted-foreground'>{factor.detail}</span>
        </span>
      </div>
    </td>
  )
}

export function TradeAssessment() {
  const [dirMNQ, setDirMNQ] = useState<Direction>('long')
  const [dirMES, setDirMES] = useState<Direction>('long')
  const [indep, setIndep] = useState(false)
  const [when, setWhen] = useState<'now' | 'at'>('now')
  const [date, setDate] = useState(() => getTradingDate())
  const [time, setTime] = useState('07:15')
  const [report, setReport] = useState<AssessmentReport | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [committedAt, setCommittedAt] = useState<string | null>(null)
  const [disabled, setDisabled] = useState<Set<string>>(new Set())
  const [required, setRequired] = useState<Set<string>>(new Set())
  const [showHow, setShowHow] = useState(false)

  const effMES = indep ? dirMES : dirMNQ

  const runAssessment = useCallback(async (at?: string) => {
    setLoading(true)
    setError(null)
    try {
      const rep = await api.getAssessment(dirMNQ, effMES, at, [...disabled], [...required])
      setReport(rep)
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Assessment failed')
    } finally {
      setLoading(false)
    }
  }, [dirMNQ, effMES, disabled, required])

  const toggleIn = (set: (fn: (prev: Set<string>) => Set<string>) => void) => (key: string) =>
    set((prev) => {
      const next = new Set(prev)
      if (next.has(key)) next.delete(key)
      else next.add(key)
      return next
    })
  const toggleFactor = toggleIn(setDisabled)
  const toggleRequired = toggleIn(setRequired)

  // A direction toggle re-assesses automatically: now-mode against the live moment, at-mode
  // against the already-committed moment (a fresh date/time still waits for the Assess button).
  useEffect(() => {
    if (when === 'now') {
      void runAssessment()
    } else if (committedAt) {
      void runAssessment(committedAt)
    }
  }, [when, runAssessment, committedAt])

  const staged = `${date}T${time}:00`
  const dirty = when === 'at' && staged !== committedAt

  const handleAssess = () => {
    setCommittedAt(staged)
    void runAssessment(staged)
  }

  // Step the moment by whole 5m candles (rolling across hour/day), then re-assess immediately —
  // a candle scrubber, not a value edit, so it commits instead of waiting for the Assess button.
  const stepMoment = (deltaMin: number) => {
    const base = new Date(`${date}T${time}:00`)
    base.setMinutes(base.getMinutes() + deltaMin)
    const pad = (n: number) => String(n).padStart(2, '0')
    const nd = `${base.getFullYear()}-${pad(base.getMonth() + 1)}-${pad(base.getDate())}`
    const nt = `${pad(base.getHours())}:${pad(base.getMinutes())}`
    setDate(nd)
    setTime(nt)
    const next = `${nd}T${nt}:00`
    setCommittedAt(next)
    void runAssessment(next)
  }

  const instruments = report?.instruments ?? []
  const byTicker = (tk: string) => instruments.find((i) => i.ticker === tk)
  const whenStr = report ? fmtWhen(report) : ''

  return (
    <div className='w-full'>
      <h1 className='mb-3 text-2xl font-bold tracking-tight'>Trade Assessment</h1>

      <div className='mb-5 rounded-lg border border-border bg-card'>
        <button
          type='button'
          onClick={() => setShowHow((v) => !v)}
          aria-expanded={showHow}
          className='flex w-full items-center gap-2 px-4 py-2.5 text-left text-[13px] font-semibold text-foreground'
        >
          <ChevronRight
            className={`h-4 w-4 flex-none text-muted-foreground transition-transform ${
              showHow ? 'rotate-90' : ''
            }`}
          />
          How assessment works
        </button>
        {showHow && (
          <div className='space-y-3 border-t border-border px-4 py-3 text-[13px] leading-relaxed'>
            <p className='text-muted-foreground'>
              This is an <em>advisory</em>{' '}
              read — it never opens or blocks a trade. The engine sorts the factors into three
              groups and asks three questions. The recommendation is a{' '}
              <b className='text-foreground'>decision tree, not a weighted score</b>{' '}
              — it doesn&apos;t add factors up.
            </p>

            <div>
              <div className='font-semibold text-foreground'>
                1. Is there a setup?{' '}
                <span className='font-normal text-muted-foreground'>(the gate)</span>
              </div>
              <ul className='mt-1 list-disc space-y-1 pl-5 text-muted-foreground'>
                <li>
                  <b className='text-foreground'>Support</b> = either <b>Confluence</b>{' '}
                  is positive (structural levels stacked on your side) <b>or</b> <b>Dynamic mean</b>
                  {' '}
                  is positive (price with the MAs/VWAP on your side).
                </li>
                <li>
                  If Confluence points the <em>other</em> way and nothing supports your side →{' '}
                  <b className='text-foreground'>PASS</b> (no edge).
                </li>
                <li>
                  If neither Confluence nor Dynamic mean supports you →{' '}
                  <b className='text-foreground'>PASS</b> (no setup).
                </li>
              </ul>
            </div>

            <div>
              <div className='font-semibold text-foreground'>
                2. Is now the moment?{' '}
                <span className='font-normal text-muted-foreground'>
                  (only asked once a setup exists)
                </span>
              </div>
              <ul className='mt-1 list-disc space-y-1 pl-5 text-muted-foreground'>
                <li>
                  Timing is <b className='text-foreground'>ready</b> when <b>Approach</b>{' '}
                  is positive (price actually swung <em>into</em> the level) and <b>Trigger</b>{' '}
                  is positive (a reject/confirmation printed). Factors not built yet count as
                  &ldquo;ready&rdquo; so they never block.
                </li>
                <li>
                  If <b>Session time</b> is a known <b>dead window</b>{' '}
                  (the validated 02:30 / 10:00 / 11:00 PT losers) → capped at{' '}
                  <b className='text-foreground'>WAIT-FOR</b>, never TAKE.
                </li>
                <li>
                  Into the RTH close: <b>12:30–12:45 PT</b>{' '}
                  trims confidence one notch (still tradable); <b>12:45 → close</b>{' '}
                  offers no new setups → <b className='text-red-500'>PASS</b>.
                </li>
              </ul>
            </div>

            <div>
              <div className='font-semibold text-foreground'>3. The verdict</div>
              <ul className='mt-1 list-disc space-y-1 pl-5 text-muted-foreground'>
                <li>
                  Setup + timing ready + <b>no negative factor</b> →{' '}
                  <b className='text-green-500'>TAKE</b>.
                </li>
                <li>
                  Setup but timing not confirmed (or a caveat stands) →{' '}
                  <b className='text-amber-500'>WAIT-FOR</b>{' '}
                  — and it names why (&ldquo;price hasn&apos;t approached&rdquo;, &ldquo;no trigger
                  printed&rdquo;).
                </li>
                <li>
                  Otherwise → <b className='text-red-500'>PASS</b>.
                </li>
              </ul>
            </div>

            <div>
              <div className='font-semibold text-foreground'>Confidence</div>
              <p className='mt-1 text-muted-foreground'>
                Separate and simple: <b className='text-foreground'>high</b>{' '}
                when factors strongly agree (≥3 aligned, none opposing),{' '}
                <b className='text-foreground'>low</b> when evidence is genuinely mixed (positives
                {' '}
                <em>and</em> negatives present), else <b className='text-foreground'>medium</b>.
              </p>
            </div>

            <p className='text-muted-foreground'>
              <b className='text-foreground'>Key properties:</b>{' '}
              a single opposing factor blocks a TAKE (drops it to WAIT-FOR); the dead-window and
              &ldquo;structure against you&rdquo; rules can veto; toggling a factor off with its 👁
              removes its vote; and marking one <b className='text-foreground'>req</b>{' '}
              means the lean won&apos;t reach TAKE unless that factor is positive (your &ldquo;never
              TAKE without X&rdquo; gate).
            </p>

            <p className='text-[12px] text-muted-foreground/80'>
              Historical moments: FVG zone health is <em>today&apos;s</em>{' '}
              (not reconstructable), RSIDIR is unavailable, and TRCDIR is reconstructed from the
              last regime flip — the banner flags these when they apply.
            </p>
          </div>
        )}
      </div>

      <div className='flex flex-wrap items-end gap-5 rounded-xl border border-border bg-card p-4'>
        <DirectionSeg
          label={indep ? 'MNQ direction' : 'Direction'}
          value={dirMNQ}
          onChange={setDirMNQ}
        />
        {indep && <DirectionSeg label='MES direction' value={dirMES} onChange={setDirMES} />}

        <div className='flex flex-col gap-1.5'>
          <span className='text-[10.5px]'>&nbsp;</span>
          <button
            type='button'
            onClick={() => setIndep((v) => !v)}
            aria-pressed={indep}
            className={`inline-flex items-center gap-2 rounded-md border border-dashed px-3 py-2 text-[12px] transition-colors ${
              indep
                ? 'border-blue-500 text-foreground'
                : 'border-border text-muted-foreground hover:text-foreground'
            }`}
          >
            <span
              className={`grid h-3.5 w-3.5 place-items-center rounded-sm border text-[10px] leading-none ${
                indep ? 'border-blue-500 bg-blue-600 text-white' : 'border-border'
              }`}
            >
              {indep ? '✓' : ''}
            </span>
            independent per-instrument
          </button>
        </div>

        <div className='flex flex-col gap-1.5'>
          <span className='text-[10.5px] uppercase tracking-[0.14em] text-muted-foreground'>
            When
          </span>
          <div className='inline-flex rounded-md border border-border bg-background p-0.5'>
            {(['now', 'at'] as const).map((w) => (
              <button
                key={w}
                type='button'
                onClick={() => setWhen(w)}
                aria-pressed={when === w}
                className={`rounded px-4 py-1.5 text-[12.5px] transition-colors ${
                  when === w
                    ? 'bg-blue-600 font-semibold text-white'
                    : 'text-muted-foreground hover:text-foreground'
                }`}
              >
                {w === 'now' ? 'Now' : 'At a time'}
              </button>
            ))}
          </div>
        </div>

        <div className='flex flex-col gap-1.5'>
          <span className='text-[10.5px] uppercase tracking-[0.14em] text-muted-foreground'>
            Moment (PT)
          </span>
          <div className='flex gap-2'>
            <input
              type='date'
              value={date}
              disabled={when !== 'at'}
              onChange={(e) => setDate(e.target.value)}
              className='rounded-md border border-border bg-background px-2.5 py-1.5 text-[12.5px] disabled:opacity-40'
            />
            <input
              type='time'
              value={time}
              disabled={when !== 'at'}
              onChange={(e) => setTime(e.target.value)}
              className='rounded-md border border-border bg-background px-2.5 py-1.5 text-[12.5px] disabled:opacity-40'
            />
            <div className='flex flex-col justify-center overflow-hidden rounded-md border border-border'>
              <button
                type='button'
                onClick={() => stepMoment(5)}
                disabled={when !== 'at' || loading}
                aria-label='Forward one 5-minute candle'
                title='+5 min'
                className='flex flex-1 items-center bg-background px-1.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40'
              >
                <ChevronUp className='h-3.5 w-3.5' />
              </button>
              <button
                type='button'
                onClick={() => stepMoment(-5)}
                disabled={when !== 'at' || loading}
                aria-label='Back one 5-minute candle'
                title='−5 min'
                className='flex flex-1 items-center border-t border-border bg-background px-1.5 text-muted-foreground hover:bg-muted hover:text-foreground disabled:opacity-40'
              >
                <ChevronDown className='h-3.5 w-3.5' />
              </button>
            </div>
          </div>
        </div>

        {when === 'at' && (
          <button
            type='button'
            onClick={handleAssess}
            disabled={!dirty || loading}
            className='ml-auto rounded-md bg-blue-600 px-5 py-2.5 text-[13px] font-semibold tracking-[0.04em] text-white transition hover:brightness-110 disabled:cursor-default disabled:bg-background disabled:text-muted-foreground disabled:ring-1 disabled:ring-inset disabled:ring-border'
          >
            {dirty ? 'Assess moment' : 'Assessed'}
          </button>
        )}
      </div>

      {report?.is_historical && report.caveats && (
        <div className='mt-4 flex gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 p-3 text-[12px] leading-relaxed'>
          <AlertTriangle className='mt-0.5 h-3.5 w-3.5 flex-none text-amber-500' />
          <div className='flex flex-col gap-0.5'>
            <div>
              <b className='font-bold tracking-[0.02em] text-amber-500'>Historical assessment</b>
              {' '}
              — every query bounded to the selected moment; read the caveats:
            </div>
            {report.caveats.fvg_health_no_history && (
              <div className='text-muted-foreground'>
                FVG boundaries use <em>today&apos;s</em>{' '}
                zone health (no history) — lower confidence on FVG-derived levels.
              </div>
            )}
            <div className='text-muted-foreground'>
              RSIDIR overlay: <em>{report.caveats.rsidir}</em>. TRCDIR:{' '}
              <em>{report.caveats.trcdir}</em>
              {report.caveats.trc_reconstruction_note
                ? ` (${report.caveats.trc_reconstruction_note})`
                : ''}.
            </div>
            {report.caveats.contract_note && (
              <div className='text-muted-foreground'>{report.caveats.contract_note}</div>
            )}
          </div>
        </div>
      )}

      {error && (
        <div className='mt-4 rounded-lg border border-red-500/40 bg-red-500/10 p-3 text-[13px] text-red-500'>
          {error}
        </div>
      )}

      {loading && !report && (
        <div className='mt-6 text-[13px] text-muted-foreground'>Assessing…</div>
      )}

      {report && (
        <>
          <div className='mt-5 grid grid-cols-1 gap-3.5 md:grid-cols-2'>
            {instruments.map((inst) => <LeanCard key={inst.ticker} inst={inst} when={whenStr} />)}
          </div>

          <p className='mt-6 text-[11.5px] text-muted-foreground'>
            <b className='text-foreground'>👁</b> excludes a factor from the recommendation;{' '}
            <b className='text-foreground'>req</b>{' '}
            means it must be positive for a TAKE (else capped at WAIT-FOR). The lean recomputes
            live.
          </p>
          <div className='mt-2 overflow-x-auto'>
            <table className='w-full min-w-[660px] border-collapse'>
              <thead>
                <tr>
                  <th className='w-[188px] border-b border-border px-3.5 pb-2.5 text-left text-[10.5px] uppercase tracking-[0.14em] text-muted-foreground'>
                    Factor
                  </th>
                  {instruments.map((inst) => (
                    <th
                      key={inst.ticker}
                      className='border-b border-border px-3.5 pb-2.5 text-left text-[12px] tracking-[0.05em]'
                    >
                      {inst.ticker}{' '}
                      <small className='text-[10px] tracking-[0.06em] text-muted-foreground'>
                        {inst.direction.toUpperCase()}
                      </small>
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {GROUP_META.map(({ group, label, ask }) => {
                  const rows = orderedFactors(instruments, group)
                  if (rows.length === 0) return null
                  return (
                    <FactorGroupRows
                      key={group}
                      label={label}
                      ask={ask}
                      rows={rows}
                      instruments={instruments}
                      byTicker={byTicker}
                      disabled={disabled}
                      required={required}
                      onToggle={toggleFactor}
                      onToggleRequired={toggleRequired}
                    />
                  )
                })}
              </tbody>
            </table>
          </div>
        </>
      )}
    </div>
  )
}

// The union of factor {key,label} for a group, in first-seen order across instruments — so a
// factor present on only one instrument (or added to the backend later) still gets a row.
function orderedFactors(
  instruments: InstrumentAssessment[],
  group: FactorGroup,
): { key: string; label: string }[] {
  const seen = new Set<string>()
  const out: { key: string; label: string }[] = []
  for (const inst of instruments) {
    for (const f of inst.factors) {
      if (f.group === group && !seen.has(f.key)) {
        seen.add(f.key)
        out.push({ key: f.key, label: f.label })
      }
    }
  }
  return out
}

function FactorGroupRows(
  { label, ask, rows, instruments, byTicker, disabled, required, onToggle, onToggleRequired }: {
    label: string
    ask: string
    rows: { key: string; label: string }[]
    instruments: InstrumentAssessment[]
    byTicker: (tk: string) => InstrumentAssessment | undefined
    disabled: Set<string>
    required: Set<string>
    onToggle: (key: string) => void
    onToggleRequired: (key: string) => void
  },
) {
  return (
    <>
      <tr>
        <td
          colSpan={instruments.length + 1}
          className='border-b border-border/70 px-3.5 pb-1.5 pt-4'
        >
          <span className='text-[11px] font-bold uppercase tracking-[0.18em] text-blue-500'>
            {label}
          </span>
          <span className='ml-3 font-sans text-[12px] italic text-muted-foreground'>{ask}</span>
        </td>
      </tr>
      {rows.map((r) => {
        const off = disabled.has(r.key)
        const req = required.has(r.key)
        return (
          <tr key={r.key}>
            <td className='w-[188px] border-b border-border px-3.5 py-2.5'>
              <div className='flex items-center gap-2'>
                <button
                  type='button'
                  onClick={() => onToggle(r.key)}
                  aria-pressed={!off}
                  title={off ? 'Include in recommendation' : 'Exclude from recommendation'}
                  className={`flex items-center gap-2 text-[13px] transition-colors ${
                    off
                      ? 'text-muted-foreground/50 line-through'
                      : 'text-muted-foreground hover:text-foreground'
                  }`}
                >
                  {off
                    ? <EyeOff className='h-3.5 w-3.5 flex-none' />
                    : <Eye className='h-3.5 w-3.5 flex-none' />}
                  {r.label}
                </button>
                <button
                  type='button'
                  onClick={() => onToggleRequired(r.key)}
                  disabled={off}
                  aria-pressed={req}
                  title={req ? 'Required for a TAKE' : 'Mark required for a TAKE'}
                  className={`rounded px-1.5 py-0.5 text-[9.5px] font-semibold uppercase tracking-wide transition-colors disabled:opacity-30 ${
                    req
                      ? 'bg-blue-600 text-white'
                      : 'text-muted-foreground/60 ring-1 ring-inset ring-border hover:text-foreground'
                  }`}
                >
                  req
                </button>
              </div>
            </td>
            {instruments.map((inst) => (
              <FactorCell
                key={inst.ticker}
                off={off}
                factor={byTicker(inst.ticker)?.factors.find((f) => f.key === r.key)}
              />
            ))}
          </tr>
        )
      })}
    </>
  )
}
