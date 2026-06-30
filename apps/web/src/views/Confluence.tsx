import { api } from '@/api/client'
import type { ConfluenceConfig } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { Loader2 } from 'lucide-react'
import { useEffect, useState } from 'react'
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

export function Confluence() {
  const [cfg, setCfg] = useState<ConfluenceConfig | null>(null)
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)

  useEffect(() => {
    api.getConfluenceConfig()
      .then(setCfg)
      .catch((e) => toast.error(`Failed to load confluence config: ${e.message}`))
      .finally(() => setLoading(false))
  }, [])

  const set = <K extends keyof ConfluenceConfig>(key: K, value: ConfluenceConfig[K]) => {
    setCfg((c) => (c ? { ...c, [key]: value } : c))
  }
  const setSource = (key: keyof ConfluenceConfig['sources'], value: boolean) => {
    setCfg((c) => (c ? { ...c, sources: { ...c.sources, [key]: value } } : c))
  }

  const save = async () => {
    if (!cfg) return
    setSaving(true)
    try {
      const saved = await api.updateConfluenceConfig(cfg)
      setCfg(saved)
      toast.success('Confluence settings saved')
    } catch (e) {
      toast.error(`Save failed: ${(e as Error).message}`)
    } finally {
      setSaving(false)
    }
  }

  if (loading || !cfg) {
    return (
      <div className='flex items-center justify-center py-16 text-muted-foreground'>
        <Loader2 className='h-5 w-5 animate-spin mr-2' /> Loading confluence settings…
      </div>
    )
  }

  const num = (
    key: keyof ConfluenceConfig,
    step = 1,
  ) => (
    <input
      type='number'
      step={step}
      className={NUM}
      value={cfg[key] as number}
      onChange={(e) => set(key, Number(e.target.value) as never)}
    />
  )

  return (
    <div className='max-w-2xl space-y-4'>
      <div className='flex items-center justify-between'>
        <div>
          <h2 className='text-lg font-semibold'>Confluence Detector</h2>
          <p className='text-sm text-muted-foreground'>
            Advisory level-confluence heads-up (TTS / push only). Never opens a trade.
          </p>
        </div>
        <Button onClick={save} disabled={saving} className='bg-green-600 hover:bg-green-700'>
          {saving ? <Loader2 className='h-4 w-4 animate-spin' /> : 'Save'}
        </Button>
      </div>

      <Card>
        <CardContent className='pt-4 divide-y divide-border/40'>
          <Field label='Enabled' path='confluence.enabled'>
            <input
              type='checkbox'
              className='h-4 w-4'
              checked={cfg.enabled}
              onChange={(e) => set('enabled', e.target.checked)}
            />
          </Field>
          <Field label='Ticker' path='confluence.ticker'>
            <input
              className={NUM}
              value={cfg.ticker}
              onChange={(e) => set('ticker', e.target.value)}
            />
          </Field>
          <Field label='Proximity (MNQ pts, ×0.4 on ES/MES)' path='confluence.proximity_pts'>
            {num('proximity_pts', 0.5)}
          </Field>
          <Field label='Per-source vote cap' path='confluence.per_source_vote_cap'>
            {num('per_source_vote_cap')}
          </Field>
          <Field
            label='Dynamic level max age (min)'
            path='confluence.dynamic_level_max_age_min'
          >
            {num('dynamic_level_max_age_min', 0.5)}
          </Field>
          <Field label='Re-alert cooldown (MNQ pts, 0=off)' path='confluence.cooldown_pts'>
            {num('cooldown_pts', 1)}
          </Field>
        </CardContent>
      </Card>

      <Card>
        <CardContent className='pt-4 divide-y divide-border/40'>
          <div className='text-xs uppercase tracking-wide text-muted-foreground pb-2'>
            Level sources
          </div>
          {([
            ['vpl', 'VP-HD (POC/VAH/VAL)'],
            ['kdl', 'Key Daily Levels'],
            ['ma', 'Moving Averages'],
            ['rvw', 'Rolling VWAP'],
            ['2dvw', '2-Day VWAP'],
          ] as const).map(([key, label]) => (
            <Field key={key} label={label} path={`confluence.sources.${key}`}>
              <input
                type='checkbox'
                className='h-4 w-4'
                checked={cfg.sources[key]}
                onChange={(e) =>
                  setSource(key, e.target.checked)}
              />
            </Field>
          ))}
        </CardContent>
      </Card>

      <Card>
        <CardContent className='pt-4 divide-y divide-border/40'>
          <div className='text-xs uppercase tracking-wide text-muted-foreground pb-2'>
            Grading & direction
          </div>
          <Field label='B+ at total ≥' path='confluence.grade_bplus'>{num('grade_bplus')}</Field>
          <Field label='A at total ≥' path='confluence.grade_a'>{num('grade_a')}</Field>
          <Field label='A+ at total ≥' path='confluence.grade_aplus'>{num('grade_aplus')}</Field>
          <Field label='Minimum grade to alert' path='confluence.min_grade'>
            <select
              className={SEL}
              value={cfg.min_grade}
              onChange={(e) => set('min_grade', e.target.value as ConfluenceConfig['min_grade'])}
            >
              {['B', 'B+', 'A', 'A+'].map((g) => <option key={g} value={g}>{g}</option>)}
            </select>
          </Field>
          <Field label='Alert on setups' path='confluence.alert_dir'>
            <select
              className={SEL}
              value={cfg.alert_dir}
              onChange={(e) => set('alert_dir', e.target.value as ConfluenceConfig['alert_dir'])}
            >
              {['Both', 'Long only', 'Short only'].map((d) => <option key={d} value={d}>{d}
              </option>)}
            </select>
          </Field>
        </CardContent>
      </Card>

      <Card>
        <CardContent className='pt-4 divide-y divide-border/40'>
          <div className='text-xs uppercase tracking-wide text-muted-foreground pb-2'>
            Directional overlays & push
          </div>
          <Field label='Adaptive RSI overlay (±1)' path='confluence.use_rsi_overlay'>
            <input
              type='checkbox'
              className='h-4 w-4'
              checked={cfg.use_rsi_overlay}
              onChange={(e) => set('use_rsi_overlay', e.target.checked)}
            />
          </Field>
          <Field label='Trend Regime overlay (−1 counter)' path='confluence.use_trc_overlay'>
            <input
              type='checkbox'
              className='h-4 w-4'
              checked={cfg.use_trc_overlay}
              onChange={(e) => set('use_trc_overlay', e.target.checked)}
            />
          </Field>
          <Field label='Overlay stale window (min)' path='confluence.overlay_stale_min'>
            {num('overlay_stale_min', 0.5)}
          </Field>
          <Field label='Push escalation' path='confluence.push_mode'>
            <select
              className={SEL}
              value={cfg.push_mode}
              onChange={(e) => set('push_mode', e.target.value as ConfluenceConfig['push_mode'])}
            >
              {['Off', 'P1!', 'P2'].map((p) => <option key={p} value={p}>{p}</option>)}
            </select>
          </Field>
        </CardContent>
      </Card>
    </div>
  )
}
