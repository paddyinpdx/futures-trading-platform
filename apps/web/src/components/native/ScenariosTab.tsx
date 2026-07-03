import { api } from '@/api/client'
import type { PriorRthFailedBreakoutConfig, ScenariosConfig } from '@/api/types'
import { SaveStatusText } from '@/components/common/SaveStatusText'
import { Card, CardContent } from '@/components/ui/card'
import { useAutoSave } from '@/hooks/useAutoSave'
import { Loader2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

const SEL = 'px-3 py-2 bg-background border rounded-md text-sm'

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

export function ScenariosTab() {
  const [cfg, setCfg] = useState<ScenariosConfig | null>(null)
  const [loading, setLoading] = useState(true)
  const cfgRef = useRef<ScenariosConfig | null>(null)
  const { status, saveDebounced } = useAutoSave(
    (c: ScenariosConfig) => api.updateScenariosConfig(c),
  )

  useEffect(() => {
    api.getScenariosConfig()
      .then((c) => {
        cfgRef.current = c
        setCfg(c)
      })
      .catch((e) => toast.error(`Failed to load scenarios config: ${e.message}`))
      .finally(() => setLoading(false))
  }, [])

  const commit = (next: ScenariosConfig) => {
    cfgRef.current = next
    setCfg(next)
    saveDebounced(next)
  }

  const renderPrthfb = (c: ScenariosConfig) => {
    const s = c.prior_rth_failed_breakout
    const setS = (next: PriorRthFailedBreakoutConfig) =>
      commit({ ...c, prior_rth_failed_breakout: next })

    return (
      <Card>
        <CardContent className='space-y-4 pt-4'>
          <div className='space-y-1'>
            <span className='text-base font-semibold'>🎯 Prior-RTH Failed Breakout</span>
            <p className='max-w-prose text-sm text-muted-foreground'>
              Price sweeps or temporarily holds beyond the prior RTH session's high or low but then
              fails to ultimately reclaim it, leading to a failed break (bull-trap short / bear-trap
              long).
            </p>
          </div>

          <div className='divide-y divide-border/40'>
            <Field label='Ticker' path='scenarios.prior_rth_failed_breakout.ticker'>
              <select
                className={SEL}
                value={s.ticker}
                onChange={(e) =>
                  setS({ ...s, ticker: e.target.value as PriorRthFailedBreakoutConfig['ticker'] })}
              >
                <option value='both'>Both</option>
                <option value='MES'>MES</option>
                <option value='MNQ'>MNQ</option>
              </select>
            </Field>
            <Field label='RTH Level' path='scenarios.prior_rth_failed_breakout.rth_level'>
              <select
                className={SEL}
                value={s.rth_level}
                onChange={(e) =>
                  setS({
                    ...s,
                    rth_level: e.target.value as PriorRthFailedBreakoutConfig['rth_level'],
                  })}
              >
                <option value='both'>Both</option>
                <option value='high'>High</option>
                <option value='low'>Low</option>
              </select>
            </Field>
          </div>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className='space-y-4'>
      <div className='flex items-center justify-between gap-3'>
        <h3 className='text-lg font-semibold'>Scenario Alert Configuration</h3>
        <SaveStatusText status={status} />
      </div>
      {loading || !cfg
        ? (
          <div className='flex items-center justify-center py-16 text-muted-foreground'>
            <Loader2 className='mr-2 h-5 w-5 animate-spin' /> Loading scenarios…
          </div>
        )
        : renderPrthfb(cfg)}
    </div>
  )
}
