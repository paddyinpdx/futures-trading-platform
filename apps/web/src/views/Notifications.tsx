import { api } from '@/api/client'
import type {
  CustomRule,
  EventNotify,
  NotificationsConfig,
  PushPriority,
  TimeCondition,
  VoiceRole,
  WakingHours,
} from '@/api/types'
import { blurOnEnter, Label, PathTip, Section } from '@/components/common/FormControls'
import { SaveStatusText } from '@/components/common/SaveStatusText'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { useAutoSave } from '@/hooks/useAutoSave'
import { ChevronDown, Plus, Trash2 } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { toast } from 'sonner'

const VOICE_IDS = [
  'Ruth',
  'Matthew',
  'Stephen',
  'Danielle',
  'Gregory',
  'Joanna',
  'Kendra',
  'Kimberly',
  'Salli',
  'Joey',
]

const VOICE_ROLES: Array<[VoiceRole, string]> = [
  ['scheduled', 'Scheduled'],
  ['bullish', 'Bullish'],
  ['bearish', 'Bearish'],
  ['default', 'Default'],
]

const PUSH_PRIORITIES: Array<[PushPriority, string]> = [
  ['waking', 'Standard (Waking Hours Only)'],
  ['all_hours', 'Standard (All Hours)'],
  ['critical', 'Critical'],
]

const DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const
const WEEKDAYS = ['mon', 'tue', 'wed', 'thu', 'fri']

const TRADE_ALERT_EVENTS: Array<[string, string]> = [
  ['trade_alerts.fvgrev', 'FVG Reversal (FVGREV)'],
  ['trade_alerts.bbrev_cross_spx', 'SPX BBREV Cross'],
  ['trade_alerts.bbrev_div_spx', 'SPX BBREV Divergence'],
  ['trade_alerts.nwc', 'Noteworthy Candle (NWC)'],
  ['trade_alerts.wyckswp', 'Wyckoff Spring/Upthrust'],
  ['trade_alerts.qm', 'Quasimodo (QM)'],
  ['trade_alerts.lrctag', 'Linear Regression Channel Tag (LRCTAG)'],
  ['trade_alerts.htfpvtswp', 'HTF Pivot Sweep (HTFPVTSWP)'],
  ['trade_alerts.adzx', 'AD Zero Cross (ADZX)'],
  ['trade_alerts.trc', 'Trend Regime Change (TRC)'],
  ['trade_alerts.vmvtrev', 'VMVT Triple Confluence (VMVTREV)'],
  ['trade_alerts.pochvntag', 'POC HVN Tag (POCHVNTAG)'],
  ['trade_alerts.conf', 'Confluence (CONF)'],
  ['trade_alerts.manual', 'Manual TV Alerts'],
]

const LIFECYCLE_EVENTS: Array<[string, string]> = [
  ['lifecycle.opens', 'Trade Opened'],
  ['lifecycle.closes', 'Trade Closed'],
  ['lifecycle.partials', 'Partial Close'],
  ['lifecycle.approval', 'Approval Required'],
  ['lifecycle.cancels', 'Order Cancelled'],
  ['lifecycle.dir_bias_block', 'Directional-Bias Block'],
]

const MARKET_EVENTS: Array<[string, string]> = [
  ['market.gaps', 'Gap Detected'],
  ['market.fvg_new', 'New FVG Zone'],
  ['market.candle_narrative', 'Candle-Close Narrative'],
]

const LEVEL_CROSS_EVENTS: Array<[string, string]> = [
  ['level_cross.prior_rth_high', 'Prior RTH High'],
  ['level_cross.prior_rth_low', 'Prior RTH Low'],
  ['level_cross.on_high', 'Overnight High'],
  ['level_cross.on_low', 'Overnight Low'],
  ['level_cross.settlement', 'Settlement'],
  ['level_cross.poc', 'POC'],
  ['level_cross.vah', 'VAH'],
  ['level_cross.val', 'VAL'],
  ['level_cross.prior_halfback', 'Prior Halfback'],
]

const DEFAULT_EVENT: EventNotify = { tts: true, push: false, push_priority: 'waking' }

const CTRL_CLS = 'px-2 py-1 border rounded-md bg-background text-sm'

function Toggle(
  { checked, onChange, path }: {
    checked: boolean
    onChange: (v: boolean) => void
    path?: string
  },
) {
  const btn = (
    <button
      type='button'
      onClick={() => onChange(!checked)}
      className={`relative inline-flex h-5 w-9 items-center rounded-full transition-colors cursor-pointer ${
        checked ? 'bg-emerald-500' : 'bg-zinc-600'
      }`}
    >
      <span
        className={`inline-block h-3.5 w-3.5 rounded-full bg-white transition-transform ${
          checked ? 'translate-x-[18px]' : 'translate-x-[3px]'
        }`}
      />
    </button>
  )
  return path ? <PathTip path={path}>{btn}</PathTip> : btn
}

function PrioritySelect(
  { value, onChange, disabled, path, title }: {
    value: PushPriority
    onChange: (v: PushPriority) => void
    disabled?: boolean
    path: string
    title?: string
  },
) {
  return (
    <PathTip path={path}>
      <select
        value={value}
        disabled={disabled}
        title={title}
        onChange={(e) => onChange(e.target.value as PushPriority)}
        className={`${CTRL_CLS} disabled:opacity-40`}
      >
        {PUSH_PRIORITIES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
      </select>
    </PathTip>
  )
}

export function Notifications() {
  const [config, setConfig] = useState<NotificationsConfig | null>(null)
  const [loading, setLoading] = useState(true)
  // Mirror of the latest local config so blur-triggered flushes read fresh state
  // without threading the value through every input handler.
  const configRef = useRef<NotificationsConfig | null>(null)
  const { status, saveNow, saveDebounced } = useAutoSave(
    (cfg: NotificationsConfig) => api.updateNotificationsConfig(cfg),
  )

  const load = () => {
    api.getNotificationsConfig()
      .then((cfg) => {
        const clone = JSON.parse(JSON.stringify(cfg)) as NotificationsConfig
        configRef.current = clone
        setConfig(clone)
      })
      .catch((e) => toast.error(`Failed to load notifications config: ${e.message}`))
      .finally(() => setLoading(false))
  }

  useEffect(() => {
    load()
  }, [])

  // Local state is the source of truth: update it (and the mirror) first, then
  // persist. `commit` debounces the toggle/select path; `commitNow` is for the
  // add/delete path; text/number/time inputs edit locally and `flush` on blur.
  const setLocal = (next: NotificationsConfig) => {
    configRef.current = next
    setConfig(next)
  }
  const commit = (next: NotificationsConfig) => {
    setLocal(next)
    saveDebounced(next)
  }
  const commitNow = (next: NotificationsConfig) => {
    setLocal(next)
    saveNow(next)
  }
  const flush = () => {
    if (configRef.current) saveNow(configRef.current)
  }

  if (loading || !config) {
    return (
      <div className='flex items-center justify-center h-64 text-muted-foreground'>
        Loading notification settings…
      </div>
    )
  }

  const withWaking = (patch: Partial<WakingHours>): NotificationsConfig => ({
    ...config,
    waking_hours: { ...config.waking_hours, ...patch },
  })

  const setVoice = (role: VoiceRole, voiceId: string) =>
    commit({ ...config, voices: { ...config.voices, [role]: voiceId } })

  const getEvent = (id: string): EventNotify => config.events[id] ?? DEFAULT_EVENT
  const setEvent = (id: string, patch: Partial<EventNotify>) =>
    commit({ ...config, events: { ...config.events, [id]: { ...getEvent(id), ...patch } } })

  const addRule = () => {
    const rule: CustomRule = {
      id: crypto.randomUUID(),
      name: '',
      message: '',
      tts: true,
      push: false,
      push_priority: 'waking',
      voice: 'default',
      condition: {
        type: 'time_of_day',
        time: '09:00',
        days: [...WEEKDAYS],
        skip_holidays: true,
        early_close_only: false,
        skip_early_close: false,
      },
      enabled: true,
    }
    commitNow({ ...config, custom_rules: [...config.custom_rules, rule] })
  }

  const withRule = (idx: number, patch: Partial<CustomRule>): NotificationsConfig => ({
    ...config,
    custom_rules: config.custom_rules.map((r, i) => (i === idx ? { ...r, ...patch } : r)),
  })

  const withCondition = (idx: number, patch: Partial<TimeCondition>): NotificationsConfig => ({
    ...config,
    custom_rules: config.custom_rules.map((r, i) =>
      i === idx ? { ...r, condition: { ...r.condition, ...patch } } : r
    ),
  })

  const deleteRule = (idx: number) =>
    commitNow({ ...config, custom_rules: config.custom_rules.filter((_, i) => i !== idx) })

  const renderEventRow = (id: string, label: string) => {
    const ev = getEvent(id)
    // Manual TV alerts carry their push priority in the TradingView message token
    // (Pending/P1/P1!/P2), so the backend ignores this selector — disable it.
    const manualPriority = id === 'trade_alerts.manual'
    return (
      <div key={id} className='flex items-center gap-4 py-1.5'>
        <span className='text-sm flex-1'>{label}</span>
        <div className='flex items-center gap-1.5'>
          <span className='text-xs text-muted-foreground'>TTS</span>
          <Toggle
            checked={ev.tts}
            onChange={(v) => setEvent(id, { tts: v })}
            path={`events.${id}.tts`}
          />
        </div>
        <div className='flex items-center gap-1.5'>
          <span className='text-xs text-muted-foreground'>Push</span>
          <Toggle
            checked={ev.push}
            onChange={(v) => setEvent(id, { push: v })}
            path={`events.${id}.push`}
          />
        </div>
        <PrioritySelect
          value={ev.push_priority}
          disabled={manualPriority || !ev.push}
          onChange={(v) => setEvent(id, { push_priority: v })}
          path={`events.${id}.push_priority`}
          title={manualPriority ? 'Priority set by the TradingView alert token' : undefined}
        />
      </div>
    )
  }

  const renderEventSection = (title: string, events: Array<[string, string]>) => (
    <Section title={title}>
      <Card className='p-4 divide-y divide-border/40'>
        {events.map(([id, label]) =>
          renderEventRow(id, label)
        )}
      </Card>
    </Section>
  )

  return (
    <div className='max-w-3xl space-y-6 pb-10'>
      <div className='flex items-center justify-between sticky top-0 bg-background pb-4 border-b z-10'>
        <h2 className='text-2xl font-bold'>Notifications</h2>
        <SaveStatusText status={status} />
      </div>

      {/* Waking Hours */}
      <Section title='Waking Hours'>
        <Card className='p-4 space-y-3'>
          <div className='flex items-center gap-3'>
            <Toggle
              checked={config.waking_hours.enabled}
              onChange={(v) => commit(withWaking({ enabled: v }))}
              path='waking_hours.enabled'
            />
            <Label path='waking_hours.enabled'>Enabled</Label>
            <div className='flex items-center gap-1.5 ml-4'>
              <Label path='waking_hours.start'>Start</Label>
              <PathTip path='waking_hours.start'>
                <input
                  type='time'
                  value={config.waking_hours.start}
                  onChange={(e) => setLocal(withWaking({ start: e.target.value }))}
                  onBlur={flush}
                  onKeyDown={blurOnEnter}
                  className={CTRL_CLS}
                />
              </PathTip>
            </div>
            <div className='flex items-center gap-1.5'>
              <Label path='waking_hours.end'>End</Label>
              <PathTip path='waking_hours.end'>
                <input
                  type='time'
                  value={config.waking_hours.end}
                  onChange={(e) => setLocal(withWaking({ end: e.target.value }))}
                  onBlur={flush}
                  onKeyDown={blurOnEnter}
                  className={CTRL_CLS}
                />
              </PathTip>
            </div>
          </div>
          <p className='text-xs text-muted-foreground'>
            Push priority "Standard (Waking Hours Only)" is silenced outside this window.
          </p>
        </Card>
      </Section>

      {/* Voices */}
      <Section title='Voices'>
        <Card className='p-4 grid grid-cols-2 gap-3'>
          {VOICE_ROLES.map(([role, label]) => (
            <div key={role} className='flex items-center justify-between gap-2'>
              <Label path={`voices.${role}`}>{label}</Label>
              <PathTip path={`voices.${role}`}>
                <select
                  value={config.voices[role]}
                  onChange={(e) =>
                    setVoice(role, e.target.value)}
                  className={CTRL_CLS}
                >
                  {VOICE_IDS.map((v) => <option key={v} value={v}>{v}</option>)}
                </select>
              </PathTip>
            </div>
          ))}
        </Card>
      </Section>

      {/* Custom Notifications */}
      <Section
        title='Custom Notifications'
        action={
          <Button size='sm' variant='outline' onClick={addRule}>
            <Plus size={14} className='mr-1' />
            Add rule
          </Button>
        }
      >
        {config.custom_rules.length === 0
          ? <p className='text-sm text-muted-foreground'>No custom notifications yet.</p>
          : (
            <div className='space-y-3'>
              {config.custom_rules.map((rule, idx) => (
                <CustomRuleCard
                  key={rule.id}
                  rule={rule}
                  prefix={`custom_rules[${idx}]`}
                  onCommit={(p) => commit(withRule(idx, p))}
                  onEdit={(p) => setLocal(withRule(idx, p))}
                  onCommitCondition={(p) => commit(withCondition(idx, p))}
                  onEditCondition={(p) => setLocal(withCondition(idx, p))}
                  onFlush={flush}
                  onDelete={() => deleteRule(idx)}
                />
              ))}
            </div>
          )}
      </Section>

      {renderEventSection('Trade Alerts', TRADE_ALERT_EVENTS)}
      {renderEventSection('Trade Lifecycle', LIFECYCLE_EVENTS)}
      {renderEventSection('Market Context', MARKET_EVENTS)}
      {renderEventSection('Level Crosses', LEVEL_CROSS_EVENTS)}
    </div>
  )
}

function CustomRuleCard(
  { rule, prefix, onCommit, onEdit, onCommitCondition, onEditCondition, onFlush, onDelete }: {
    rule: CustomRule
    prefix: string
    onCommit: (patch: Partial<CustomRule>) => void
    onEdit: (patch: Partial<CustomRule>) => void
    onCommitCondition: (patch: Partial<TimeCondition>) => void
    onEditCondition: (patch: Partial<TimeCondition>) => void
    onFlush: () => void
    onDelete: () => void
  },
) {
  const [open, setOpen] = useState(true)
  return (
    <Card className='overflow-hidden'>
      <div className='flex items-center gap-3 p-3 bg-muted/30'>
        <button
          type='button'
          onClick={() => setOpen((o) => !o)}
          className='text-muted-foreground hover:text-foreground'
          title={open ? 'Collapse' : 'Expand'}
        >
          <ChevronDown size={16} className={open ? '' : '-rotate-90'} />
        </button>
        <Toggle
          checked={rule.enabled}
          onChange={(v) => onCommit({ enabled: v })}
          path={`${prefix}.enabled`}
        />
        <span className='font-medium text-sm flex-1'>{rule.name || 'Untitled rule'}</span>
        <button
          type='button'
          onClick={onDelete}
          className='text-red-600 hover:text-red-700 hover:bg-red-500/10 rounded p-1'
          title='Delete rule'
        >
          <Trash2 size={14} />
        </button>
      </div>
      {open && (
        <div className='p-4 space-y-3'>
          <div className='flex items-center gap-2'>
            <Label path={`${prefix}.name`} className='w-24 text-sm text-muted-foreground'>
              Name
            </Label>
            <PathTip path={`${prefix}.name`}>
              <input
                value={rule.name}
                onChange={(e) => onEdit({ name: e.target.value })}
                onBlur={onFlush}
                onKeyDown={blurOnEnter}
                className={`${CTRL_CLS} flex-1`}
              />
            </PathTip>
          </div>
          <div className='flex items-start gap-2'>
            <Label path={`${prefix}.message`} className='w-24 text-sm text-muted-foreground pt-1'>
              Message
            </Label>
            <PathTip path={`${prefix}.message`}>
              <textarea
                value={rule.message}
                onChange={(e) => onEdit({ message: e.target.value })}
                onBlur={onFlush}
                rows={2}
                className={`${CTRL_CLS} flex-1 resize-y`}
              />
            </PathTip>
          </div>

          <div className='flex items-center gap-4 flex-wrap'>
            <span className='text-sm text-muted-foreground'>Type</span>
            <label className='flex items-center gap-1.5 text-sm'>
              <PathTip path={`${prefix}.tts`}>
                <input
                  type='checkbox'
                  checked={rule.tts}
                  onChange={(e) => onCommit({ tts: e.target.checked })}
                  className='h-4 w-4'
                />
              </PathTip>
              TTS
            </label>
            <label className='flex items-center gap-1.5 text-sm'>
              <PathTip path={`${prefix}.push`}>
                <input
                  type='checkbox'
                  checked={rule.push}
                  onChange={(e) => onCommit({ push: e.target.checked })}
                  className='h-4 w-4'
                />
              </PathTip>
              Push
            </label>
            {rule.push && (
              <PrioritySelect
                value={rule.push_priority}
                onChange={(v) => onCommit({ push_priority: v })}
                path={`${prefix}.push_priority`}
              />
            )}
          </div>

          <div className='flex items-center gap-2'>
            <Label path={`${prefix}.voice`} className='w-24 text-sm text-muted-foreground'>
              Voice
            </Label>
            <PathTip path={`${prefix}.voice`}>
              <select
                value={rule.voice}
                onChange={(e) => onCommit({ voice: e.target.value as VoiceRole })}
                className={CTRL_CLS}
              >
                {VOICE_ROLES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select>
            </PathTip>
          </div>

          <div className='space-y-2 border-t pt-3'>
            <div className='flex items-center gap-2 flex-wrap'>
              <span className='text-sm text-muted-foreground'>Condition</span>
              <span className='text-sm'>Time of day</span>
              <PathTip path={`${prefix}.condition.time`}>
                <input
                  type='time'
                  value={rule.condition.time}
                  onChange={(e) => onEditCondition({ time: e.target.value })}
                  onBlur={onFlush}
                  onKeyDown={blurOnEnter}
                  className={CTRL_CLS}
                />
              </PathTip>
            </div>
            <div className='flex items-center gap-1.5 flex-wrap'>
              {DAYS.map((day) => {
                const active = rule.condition.days.includes(day)
                return (
                  <button
                    key={day}
                    type='button'
                    onClick={() =>
                      onCommitCondition({
                        days: active
                          ? rule.condition.days.filter((d) => d !== day)
                          : [...rule.condition.days, day],
                      })}
                    className={`px-2 py-1 rounded text-xs uppercase border transition-colors ${
                      active
                        ? 'bg-emerald-500 text-white border-emerald-500'
                        : 'bg-background text-muted-foreground border-border'
                    }`}
                  >
                    {day}
                  </button>
                )
              })}
            </div>
            <div className='flex items-center gap-4 flex-wrap'>
              <label className='flex items-center gap-1.5 text-sm'>
                <PathTip path={`${prefix}.condition.skip_holidays`}>
                  <input
                    type='checkbox'
                    checked={rule.condition.skip_holidays}
                    onChange={(e) => onCommitCondition({ skip_holidays: e.target.checked })}
                    className='h-4 w-4'
                  />
                </PathTip>
                Skip holidays
              </label>
              <label className='flex items-center gap-1.5 text-sm'>
                <PathTip path={`${prefix}.condition.early_close_only`}>
                  <input
                    type='checkbox'
                    checked={rule.condition.early_close_only}
                    onChange={(e) => onCommitCondition({ early_close_only: e.target.checked })}
                    className='h-4 w-4'
                  />
                </PathTip>
                Early-close only
              </label>
              <label className='flex items-center gap-1.5 text-sm'>
                <PathTip path={`${prefix}.condition.skip_early_close`}>
                  <input
                    type='checkbox'
                    checked={rule.condition.skip_early_close}
                    onChange={(e) => onCommitCondition({ skip_early_close: e.target.checked })}
                    className='h-4 w-4'
                  />
                </PathTip>
                Skip early-close
              </label>
            </div>
          </div>
        </div>
      )}
    </Card>
  )
}
