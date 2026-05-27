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

export function TTSSettingsDialog({ open, onOpenChange }: TTSSettingsDialogProps) {
  const [prefs, setPrefs] = useState<Record<string, boolean> | null>(null)

  useEffect(() => {
    if (!open) return
    let cancelled = false
    api
      .getTTSPreferences()
      .then(data => {
        if (!cancelled) {
          setPrefs(data.toggles)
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
              <SectionHeader title='Trade Alerts' />
              <ToggleRow
                label='FVGREV alerts'
                settingKey='tts_trade_alerts_fvgrev'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='PWR alerts'
                settingKey='tts_trade_alerts_pwr'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='PIN alerts'
                settingKey='tts_trade_alerts_pin'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='VREV alerts'
                settingKey='tts_trade_alerts_vrev'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Engulfing alerts'
                settingKey='tts_trade_alerts_e'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='U-Turn alerts (all TF)'
                settingKey='tts_trade_alerts_uturn'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='VIX SMT Divergence'
                settingKey='tts_trade_alerts_vix_smt'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='BBREV cross (SPX)'
                settingKey='tts_trade_alerts_bbrev_cross_spx'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='SMCREV alerts'
                settingKey='tts_trade_alerts_smcrev'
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
                label='Update Narrative'
                settingKey='tts_candle_close_narrative'
                prefs={prefs}
                onToggle={handleToggle}
              />
              <ToggleRow
                label='Gaps'
                settingKey='tts_gaps'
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

              <SectionHeader title='Prior Value Area Levels' />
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
