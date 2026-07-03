import { api } from '@/api/client'
import type { ConfluenceConfig, LevelCatalog, LevelSourceConfig } from '@/api/types'
import { blurOnEnter, Section } from '@/components/common/FormControls'
import { SaveStatusText } from '@/components/common/SaveStatusText'
import { Card, CardContent } from '@/components/ui/card'
import { useAutoSave } from '@/hooks/useAutoSave'
import { Loader2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

const NUM = 'w-28 px-3 py-2 bg-background border rounded-md text-sm font-mono'
const SEL = 'px-3 py-2 bg-background border rounded-md text-sm'

// JSON path shown as a hover hint, mirroring the profiles-page convention.
function Field(
  { label, path, children }: { label: string; path: string; children: React.ReactNode },
) {
  return (
    <div className='flex items-center justify-between gap-4 py-1.5'>
      <span className='text-sm' title={path}>{label}</span>
      {children}
    </div>
  )
}

const EMPTY_GROUP: LevelSourceConfig = { enabled: true, disabled_levels: [], weights: {} }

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
  const setGroup = (c: ConfluenceConfig, src: string, next: LevelSourceConfig) =>
    commit({ ...c, sources: { ...c.sources, [src]: next } })
  const toggleLevel = (c: ConfluenceConfig, src: string, name: string, on: boolean) => {
    const g = group(c, src)
    const disabled = on
      ? g.disabled_levels.filter((n) => n !== name)
      : [...g.disabled_levels, name]
    setGroup(c, src, { ...g, disabled_levels: disabled })
  }
  const levelWeight = (c: ConfluenceConfig, src: string, name: string): number =>
    group(c, src).weights?.[name] ?? 1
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
        <p className='text-sm text-muted-foreground'>
          Advisory level-confluence heads-up (TTS / push only). Never opens a trade.
        </p>
        <p className='text-xs text-muted-foreground'>
          Notification settings for CONF alerts are on the Notifications tab.
        </p>

        <Card>
          <CardContent className='pt-4 divide-y divide-border/40'>
            <Field label='Enabled' path='confluence.enabled'>
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={c.enabled}
                onChange={(e) => commit({ ...c, enabled: e.target.checked })}
              />
            </Field>
            <Field label='Ticker' path='confluence.ticker'>
              <input
                className={NUM}
                value={c.ticker}
                onChange={(e) => setLocal({ ...c, ticker: e.target.value })}
                onBlur={flush}
                onKeyDown={blurOnEnter}
              />
            </Field>
            <Field label='Proximity (MNQ pts, ×0.4 on ES/MES)' path='confluence.proximity_pts'>
              {num('proximity_pts', 0.5)}
            </Field>
            <Field label='Per-source vote cap' path='confluence.per_source_vote_cap'>
              {num('per_source_vote_cap')}
            </Field>
            <Field label='Dynamic level max age (min)' path='confluence.dynamic_level_max_age_min'>
              {num('dynamic_level_max_age_min', 0.5)}
            </Field>
            <Field
              label='VWAP overlap cluster (MNQ pts, 0=off)'
              path='confluence.vwap_overlap_cluster_pts'
            >
              {num('vwap_overlap_cluster_pts', 0.5)}
            </Field>
            <Field label='Re-alert cooldown (MNQ pts, 0=off)' path='confluence.cooldown_pts'>
              {num('cooldown_pts', 1)}
            </Field>
          </CardContent>
        </Card>

        <Card>
          <CardContent className='pt-4 space-y-4'>
            <div className='text-xs uppercase tracking-wide text-muted-foreground'>
              Level sources
            </div>
            {catalog.map(({ source, label, levels }) => {
              const g = group(c, source)
              return (
                <Section
                  key={source}
                  title={label}
                  collapsible
                  defaultOpen={false}
                  action={
                    <label
                      className='flex items-center gap-2 text-sm text-muted-foreground'
                      title={`confluence.sources.${source}.enabled`}
                    >
                      <input
                        type='checkbox'
                        className='h-4 w-4'
                        checked={g.enabled}
                        onChange={(e) => setGroup(c, source, { ...g, enabled: e.target.checked })}
                      />
                      Enabled
                    </label>
                  }
                >
                  <div
                    className={g.enabled
                      ? 'divide-y divide-border/40'
                      : 'divide-y divide-border/40 opacity-50'}
                  >
                    {levels.map((lvl) => {
                      const on = !g.disabled_levels.includes(lvl.name)
                      return (
                        <Field
                          key={lvl.name}
                          label={lvl.label}
                          path={`confluence.sources.${source}.weights.${lvl.name}`}
                        >
                          <div className='flex items-center gap-3'>
                            <input
                              type='number'
                              step={0.5}
                              min={0}
                              className='w-16 px-2 py-1 bg-background border rounded-md text-sm font-mono disabled:opacity-40'
                              title='Weight (importance ×). 1.0 = normal.'
                              disabled={!on}
                              value={levelWeight(c, source, lvl.name)}
                              onChange={(e) =>
                                setLocal(
                                  withLevelWeight(c, source, lvl.name, Number(e.target.value)),
                                )}
                              onBlur={flush}
                              onKeyDown={blurOnEnter}
                            />
                            <input
                              type='checkbox'
                              className='h-4 w-4'
                              checked={on}
                              onChange={(e) => toggleLevel(c, source, lvl.name, e.target.checked)}
                            />
                          </div>
                        </Field>
                      )
                    })}
                  </div>
                </Section>
              )
            })}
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
            <Field label='Adaptive RSI overlay (±1)' path='confluence.use_rsi_overlay'>
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={c.use_rsi_overlay}
                onChange={(e) => commit({ ...c, use_rsi_overlay: e.target.checked })}
              />
            </Field>
            <Field label='Trend Regime overlay (−1 counter)' path='confluence.use_trc_overlay'>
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
              Slope weighting
            </div>
            <p className='text-xs text-muted-foreground pb-2'>
              Multiplies a dynamic level's vote by its slope: converging amplifies, flat = 1×,
              diverging attenuates toward 0. Applies only to levels that carry a slope (today the
              Intraday MAs). Calibrate the scale against the “IMA …(slope±)” detector logs.
            </p>
            <Field label='Enable slope weighting' path='confluence.use_slope_weighting'>
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={c.use_slope_weighting}
                onChange={(e) => commit({ ...c, use_slope_weighting: e.target.checked })}
              />
            </Field>
            <Field label='Deadband (pts/bar, flat = full)' path='confluence.slope_deadband_pts'>
              {num('slope_deadband_pts', 0.1)}
            </Field>
            <Field label='Scale (pts/bar per 1.0 factor)' path='confluence.slope_scale_pts'>
              {num('slope_scale_pts', 0.5)}
            </Field>
            <Field label='Max amplification (converging)' path='confluence.slope_max_factor'>
              {num('slope_max_factor', 0.25)}
            </Field>
          </CardContent>
        </Card>
      </div>
    )
  }

  return (
    <div className='space-y-4'>
      <div className='flex items-center justify-between gap-3'>
        <h3 className='text-lg font-semibold'>Confluence Detector</h3>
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
