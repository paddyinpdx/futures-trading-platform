import { api } from '@/api/client'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { useEffect, useState } from 'react'
import { toast } from 'sonner'

interface TTSSettingsDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

interface ToggleRowProps {
  label: string
  settingKey: string
  prefs: Record<string, boolean>
  onToggle: (key: string, value: boolean) => void
}

function ToggleRow({ label, settingKey, prefs, onToggle }: ToggleRowProps) {
  const enabled = prefs[settingKey] ?? true

  return (
    <div className='flex items-center justify-between py-1.5'>
      <span className='text-sm text-foreground'>{label}</span>
      <button
        onClick={() => onToggle(settingKey, !enabled)}
        className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors cursor-pointer ${
          enabled ? 'bg-emerald-500' : 'bg-zinc-600'
        }`}
      >
        <span
          className={`inline-block h-3.5 w-3.5 rounded-full bg-white transition-transform ${
            enabled ? 'translate-x-[18px]' : 'translate-x-[3px]'
          }`}
        />
      </button>
    </div>
  )
}

function SectionHeader({ title }: { title: string }) {
  return (
    <div className='pt-3 pb-1 first:pt-0'>
      <span className='text-xs font-semibold uppercase tracking-wider text-muted-foreground'>
        {title}
      </span>
    </div>
  )
}

const TICKER_OPTIONS = ['all', 'MNQ', 'MES'] as const

function TickerChip({
  label,
  value,
  selected,
  onSelect,
}: {
  label: string
  value: string
  selected: boolean
  onSelect: (value: string) => void
}) {
  return (
    <button
      onClick={() => onSelect(value)}
      className={`px-2.5 py-1 text-xs font-medium rounded-md transition-colors cursor-pointer ${
        selected
          ? 'bg-emerald-500/20 text-emerald-400 ring-1 ring-emerald-500/40'
          : 'bg-zinc-800 text-zinc-400 hover:bg-zinc-700'
      }`}
    >
      {label}
    </button>
  )
}

export function TTSSettingsDialog({ open, onOpenChange }: TTSSettingsDialogProps) {
  const [prefs, setPrefs] = useState<Record<string, boolean> | null>(null)
  const [ticker, setTicker] = useState<string>('all')

  useEffect(() => {
    if (!open) return
    let cancelled = false
    api
      .getTTSPreferences()
      .then(data => {
        if (!cancelled) {
          setPrefs(data.toggles)
          setTicker(data.ticker ?? 'all')
        }
      })
      .catch(() => {
        if (!cancelled) toast.error('Failed to load TTS preferences')
      })
    return () => {
      cancelled = true
      setPrefs(null)
    }
  }, [open])

  const handleToggle = (key: string, value: boolean) => {
    setPrefs(prev => ({ ...prev, [key]: value }))
    api.updateTTSPreferences({ toggles: { [key]: value } }).catch(() => {
      setPrefs(prev => ({ ...prev, [key]: !value }))
      toast.error('Failed to update TTS preference')
    })
  }

  const handleTickerChange = (value: string) => {
    const prev = ticker
    setTicker(value)
    api.updateTTSPreferences({ ticker: value }).catch(() => {
      setTicker(prev)
      toast.error('Failed to update ticker filter')
    })
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className='max-w-sm'>
        <DialogHeader>
          <DialogTitle>TTS Announcements</DialogTitle>
        </DialogHeader>

        {prefs === null
          ? <div className='text-sm text-muted-foreground py-4 text-center'>Loading...</div>
          : (
            <div className='max-h-[60vh] overflow-y-auto -mx-1 px-1'>
              <SectionHeader title='Ticker Filter' />
              <div className='flex gap-2 py-1.5'>
                {TICKER_OPTIONS.map(opt => (
                  <TickerChip
                    key={opt}
                    label={opt === 'all' ? 'All' : opt}
                    value={opt}
                    selected={ticker === opt}
                    onSelect={handleTickerChange}
                  />
                ))}
              </div>

              <SectionHeader title='Trade Alerts' />
              <ToggleRow
                label='REV alerts'
                settingKey='tts_trade_alerts_rev'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='MAC alerts'
                settingKey='tts_trade_alerts_mac'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='FVGREV alerts'
                settingKey='tts_trade_alerts_fvgrev'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <ToggleRow
                label='Manual TV alerts'
                settingKey='tts_manual_alerts'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <SectionHeader title='Trade Lifecycle' />
              <ToggleRow
                label='Trade opens'
                settingKey='tts_trade_opens'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Trade closes'
                settingKey='tts_trade_closes'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <SectionHeader title='Market Conditions' />
              <ToggleRow
                label='Momentum (ripping)'
                settingKey='tts_trade_momentum'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Gaps'
                settingKey='tts_gaps'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='ON compression'
                settingKey='tts_on_compression'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <SectionHeader title='Prior RTH Levels' />
              <ToggleRow
                label='RTH high / low'
                settingKey='tts_prior_rth_high_low_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Halfback'
                settingKey='tts_prior_hb_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Settlement'
                settingKey='tts_settlement_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <SectionHeader title='Overnight Levels' />
              <ToggleRow
                label='ON high / low'
                settingKey='tts_prior_on_high_low_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <SectionHeader title='Value Area Levels' />
              <ToggleRow
                label='POC'
                settingKey='tts_poc_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='VAL'
                settingKey='tts_val_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='VAH'
                settingKey='tts_vah_cross'
                prefs={prefs}
                onToggle={handleToggle}
              />

              <SectionHeader title='System' />
              <ToggleRow
                label='Profile changes'
                settingKey='tts_profile_changes'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Scheduled'
                settingKey='tts_scheduled'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Errors'
                settingKey='tts_errors'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Daily report'
                settingKey='tts_report'
                prefs={prefs}
                onToggle={handleToggle}
              />
            </div>
          )}
      </DialogContent>
    </Dialog>
  )
}
