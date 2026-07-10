import { api } from '@/api/client'
import type { ConfluenceConfig, LevelCatalog, LevelSourceConfig } from '@/api/types'
import { blurOnEnter, InfoTip, Section } from '@/components/common/FormControls'
import { SaveStatusText } from '@/components/common/SaveStatusText'
import { Card, CardContent } from '@/components/ui/card'
import { useAutoSave } from '@/hooks/useAutoSave'
import { Loader2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

const NUM = 'w-28 px-3 py-2 bg-background border rounded-md text-sm font-mono'
const SEL = 'px-3 py-2 bg-background border rounded-md text-sm'

// JSON path shown as a hover hint (profiles-page convention); an optional `info` adds the
// blue "i" bubble (InfoTip) that explains how the setting works, like the Profiles page.
function Field(
  { label, path, info, children }: {
    label: string
    path: string
    info?: string
    children: React.ReactNode
  },
) {
  return (
    <div className='flex items-center justify-between gap-4 py-1.5'>
      <span className='flex items-center gap-1.5 text-sm' title={path}>
        {label}
        {info && <InfoTip text={info} />}
      </span>
      {children}
    </div>
  )
}

const EMPTY_GROUP: LevelSourceConfig = { weights: {} }

export function ConfluencesTab() {
  const [cfg, setCfg] = useState<ConfluenceConfig | null>(null)
  const [catalog, setCatalog] = useState<LevelCatalog>([])
  const [loading, setLoading] = useState(true)
  // Mirror of the latest local config so blur-triggered flushes read fresh state.
  const cfgRef = useRef<ConfluenceConfig | null>(null)
  const { status, saveNow, saveDebounced } = useAutoSave(
    (c: ConfluenceConfig) => api.updateConfluenceConfig(c),
  )

  useEffect(() => {
    Promise.all([api.getConfluenceConfig(), api.getConfluenceLevelCatalog()])
      .then(([c, cat]) => {
        cfgRef.current = c
        setCfg(c)
        setCatalog(cat)
      })
      .catch((e) => toast.error(`Failed to load confluence config: ${e.message}`))
      .finally(() => setLoading(false))
  }, [])

  // Local state is the source of truth: update it (and the mirror) first, then persist.
  // `commit` debounces the checkbox/select path; text/number inputs edit locally and
  // `flush` on blur.
  const setLocal = (next: ConfluenceConfig) => {
    cfgRef.current = next
    setCfg(next)
  }
  const commit = (next: ConfluenceConfig) => {
    setLocal(next)
    saveDebounced(next)
  }
  const flush = () => {
    if (cfgRef.current) saveNow(cfgRef.current)
  }

  const group = (c: ConfluenceConfig, src: string): LevelSourceConfig =>
    c.sources[src] ?? EMPTY_GROUP
  // Effective weight = operator override if set, else the level's registry default. 0 = off.
  const levelWeight = (c: ConfluenceConfig, src: string, name: string, dflt: number): number =>
    group(c, src).weights?.[name] ?? dflt
  // Pure — edit local state only; the number input flushes (saves) on blur.
  const withLevelWeight = (c: ConfluenceConfig, src: string, name: string, w: number) => {
    const g = group(c, src)
    return {
      ...c,
      sources: { ...c.sources, [src]: { ...g, weights: { ...g.weights, [name]: w } } },
    }
  }

  const renderForm = (c: ConfluenceConfig) => {
    const num = (key: keyof ConfluenceConfig, step = 1) => (
      <input
        type='number'
        step={step}
        className={NUM}
        value={c[key] as number}
        onChange={(e) => setLocal({ ...c, [key]: Number(e.target.value) } as ConfluenceConfig)}
        onBlur={flush}
        onKeyDown={blurOnEnter}
      />
    )

    return (
      <div className='space-y-4'>
        <Card>
          <CardContent className='pt-4 divide-y divide-border/40'>
            <Field label='Ticker' path='confluence.ticker'>
              <select
                className={SEL}
                value={c.ticker}
                onChange={(e) => commit({ ...c, ticker: e.target.value })}
              >
                <option value='both'>Both</option>
                <option value='MES'>MES</option>
                <option value='MNQ'>MNQ</option>
              </select>
            </Field>
            <Field label='Proximity (MNQ pts, ×0.4 on ES/MES)' path='confluence.proximity_pts'>
              {num('proximity_pts', 0.5)}
            </Field>
            <Field
              label='Per-source vote cap'
              path='confluence.per_source_vote_cap'
              info='Ceiling on any single source&apos;s summed contribution (both directions). Stops one dense source — a stack of MAs or VWAP bands — from dominating: its levels still count, but the source total is clamped to ± this many points.'
            >
              {num('per_source_vote_cap')}
            </Field>
            <Field label='Dynamic level max age (min)' path='confluence.dynamic_level_max_age_min'>
              {num('dynamic_level_max_age_min', 0.5)}
            </Field>
            <Field
              label='VWAP overlap cluster (MNQ pts, 0=off)'
              path='confluence.vwap_overlap_cluster_pts'
              info='Collapse RVW levels within this many MNQ pts (×0.4 on ES/MES) to a single vote — absorbs post-reset overlaps (weekly≈daily) and a σ band coinciding with its centerline, so a VWAP cluster does not over-count. 0 = no clustering.'
            >
              {num('vwap_overlap_cluster_pts', 0.5)}
            </Field>
            <Field
              label='Re-alert cooldown (MNQ pts, 0=off)'
              path='confluence.cooldown_pts'
              info='After a CONF fires, price must travel this many MNQ pts (×0.4 on ES/MES) before it can fire again — throttles repeat alerts while price lingers at the same confluence. 0 = no cooldown.'
            >
              {num('cooldown_pts', 1)}
            </Field>
            <Field
              label='Approach into level (MNQ pts, 0=off)'
              path='confluence.approach_pts'
              info='Require price to have swung this far (MNQ pts, ×0.4 on ES/MES) INTO the confluence before alerting — fallen this far from the swing high for a long (support), risen this far from the swing low for a short (resistance). Filters churn/drift-in setups where price never really approached. Swing extremes reset on a same-size reversal and at each RTH/ON boundary. 0 = no approach gate.'
            >
              {num('approach_pts', 5)}
            </Field>
          </CardContent>
        </Card>

        <Card>
          <CardContent className='pt-4 space-y-4'>
            <div className='text-xs uppercase tracking-wide text-muted-foreground'>
              Level weights <span className='normal-case'>— 0 disables a level</span>
            </div>
            {catalog.map(({ group: groupLabel, levels }) => (
              <Section
                key={groupLabel}
                title={groupLabel}
                titleClassName='text-sm font-semibold'
                collapsible
                defaultOpen={false}
              >
                <div className='divide-y divide-border/40'>
                  {levels.map((lvl) => (
                    <Field
                      key={`${lvl.source}:${lvl.name}`}
                      label={lvl.label}
                      path={`confluence.sources.${lvl.source}.weights.${lvl.name}`}
                    >
                      <input
                        type='number'
                        step={0.25}
                        min={0}
                        className='w-20 px-2 py-1 bg-background border rounded-md text-sm font-mono'
                        title='Weight (importance ×). 0 disables the level; 1.0 = normal.'
                        value={levelWeight(c, lvl.source, lvl.name, lvl.default_weight)}
                        onChange={(e) =>
                          setLocal(
                            withLevelWeight(c, lvl.source, lvl.name, Number(e.target.value)),
                          )}
                        onBlur={flush}
                        onKeyDown={blurOnEnter}
                      />
                    </Field>
                  ))}
                </div>
              </Section>
            ))}
          </CardContent>
        </Card>

        <Card>
          <CardContent className='pt-4 divide-y divide-border/40'>
            <div className='text-xs uppercase tracking-wide text-muted-foreground pb-2'>
              Grading & direction
            </div>
            <Field label='B+ at total ≥' path='confluence.grade_bplus'>
              {num('grade_bplus')}
            </Field>
            <Field label='A at total ≥' path='confluence.grade_a'>{num('grade_a')}</Field>
            <Field label='A+ at total ≥' path='confluence.grade_aplus'>
              {num('grade_aplus')}
            </Field>
            <Field label='Minimum grade to alert' path='confluence.min_grade'>
              <select
                className={SEL}
                value={c.min_grade}
                onChange={(e) =>
                  commit({ ...c, min_grade: e.target.value as ConfluenceConfig['min_grade'] })}
              >
                {['B', 'B+', 'A', 'A+'].map((g) => <option key={g} value={g}>{g}</option>)}
              </select>
            </Field>
            <Field label='Alert on setups' path='confluence.alert_dir'>
              <select
                className={SEL}
                value={c.alert_dir}
                onChange={(e) =>
                  commit({ ...c, alert_dir: e.target.value as ConfluenceConfig['alert_dir'] })}
              >
                {['Both', 'Long only', 'Short only'].map((d) => (
                  <option key={d} value={d}>{d}</option>
                ))}
              </select>
            </Field>
            <Field label='VWAP level required for grade' path='confluence.require_vwap_for_grade'>
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={c.require_vwap_for_grade}
                onChange={(e) => commit({ ...c, require_vwap_for_grade: e.target.checked })}
              />
            </Field>
          </CardContent>
        </Card>

        <Card>
          <CardContent className='pt-4 divide-y divide-border/40'>
            <div className='text-xs uppercase tracking-wide text-muted-foreground pb-2'>
              Directional overlays
            </div>
            <Field
              label='Adaptive RSI overlay (±1)'
              path='confluence.use_rsi_overlay'
              info='Folds the Adaptive-RSI indicator (RSIDIR) into the score as a ±1 vote: +1 when RSI agrees with the setup direction, −1 when it conflicts. When levels tie, RSI can set the direction. A read older than the overlay stale window counts as neutral (0).'
            >
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={c.use_rsi_overlay}
                onChange={(e) => commit({ ...c, use_rsi_overlay: e.target.checked })}
              />
            </Field>
            <Field
              label='Trend Regime overlay (−1 counter)'
              path='confluence.use_trc_overlay'
              info='Applies a −1 penalty when the Trend-Regime indicator (TRCDIR) points counter to the setup direction — discourages fading a strong trend. It only ever subtracts (never adds); agreeing or stale = neutral (0).'
            >
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={c.use_trc_overlay}
                onChange={(e) => commit({ ...c, use_trc_overlay: e.target.checked })}
              />
            </Field>
            <Field label='Overlay stale window (min)' path='confluence.overlay_stale_min'>
              {num('overlay_stale_min', 0.5)}
            </Field>
          </CardContent>
        </Card>

        <Card>
          <CardContent className='pt-4 divide-y divide-border/40'>
            <div className='text-xs uppercase tracking-wide text-muted-foreground pb-2'>
              Slope weighting <span className='normal-case'>— always on</span>
            </div>
            <Field
              label='Deadband (pts/bar, flat = full)'
              path='confluence.slope_deadband_pts'
              info='Aligned slope (pts/bar) at or below this counts as flat — the level votes at full weight (factor 1.0). A noise guard so a nearly-flat MA is not treated as sloping.'
            >
              {num('slope_deadband_pts', 0.1)}
            </Field>
            <Field
              label='Scale (pts/bar for full ±1 factor)'
              path='confluence.slope_scale_pts'
              info='Aligned slope (pts/bar) that produces a full ±1 factor shift: factor = 1 + clamp(slope×side / scale, −1, +1) → 0…2. Smaller = slope bites harder; a steep aligned slope doubles the vote, a steep opposing slope drives it to 0.'
            >
              {num('slope_scale_pts', 0.5)}
            </Field>
            <div className='text-[11px] uppercase tracking-wide text-muted-foreground pt-3 pb-1'>
              VWAP slope{' '}
              <span className='normal-case'>— Keryx-computed from RVW level history</span>
            </div>
            <Field
              label='VWAP lookback (min)'
              path='confluence.rvw_slope_lookback_min'
              info="Window (minutes) over which the RVW centerline's slope is measured (value now − value this many minutes ago). 15 ≈ the on-chart VWAP slope dot's 3-bar 5m lookback, so the vote weight agrees with the dot you watch. σ bands inherit their centerline's slope."
            >
              {num('rvw_slope_lookback_min', 1)}
            </Field>
            <Field
              label='VWAP deadband (MNQ pts, flat = full)'
              path='confluence.rvw_slope_deadband_pts'
              info="RVW slope (MNQ pts over the lookback, auto-scaled ×0.4 on ES/MES) at or below this counts as flat → factor 1.0. 1.0 ≈ rolling-vwap.pine's neutral dot threshold."
            >
              {num('rvw_slope_deadband_pts', 0.1)}
            </Field>
            <Field
              label='VWAP scale (MNQ pts for full ±1 factor)'
              path='confluence.rvw_slope_scale_pts'
              info="Aligned RVW slope (MNQ pts over the lookback, ×0.4 on ES/MES) beyond the deadband for a full ±1 factor shift. Smaller = slope bites harder. Calibrate against the '| RVW …(slope±)' detector heartbeat."
            >
              {num('rvw_slope_scale_pts', 0.5)}
            </Field>
          </CardContent>
        </Card>
      </div>
    )
  }

  return (
    <div className='space-y-4'>
      <div className='flex items-center justify-between gap-3'>
        <h3 className='text-lg font-semibold'>Confluence Alert Configuration</h3>
        <SaveStatusText status={status} />
      </div>
      {loading || !cfg
        ? (
          <div className='flex items-center justify-center py-16 text-muted-foreground'>
            <Loader2 className='h-5 w-5 animate-spin mr-2' /> Loading confluence settings…
          </div>
        )
        : renderForm(cfg)}
    </div>
  )
}
