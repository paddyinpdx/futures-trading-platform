import { api } from '@/api/client'
import type {
  CustomRule,
  EventNotify,
  NotificationsConfig,
  PhoneticDefaults,
  PushPriority,
  RandomMessage,
  TimeCondition,
  VoiceRole,
  WakingHours,
} from '@/api/types'
import { blurOnEnter, InfoTip, Label, PathTip, Section } from '@/components/common/FormControls'
import { SaveStatusText } from '@/components/common/SaveStatusText'
import { Button } from '@/components/ui/button'
import { Card } from '@/components/ui/card'
import { ConfirmDialog } from '@/components/ui/confirm-dialog'
import { useAutoSave } from '@/hooks/useAutoSave'
import { Check, ChevronDown, RotateCcw, Trash2 } from 'lucide-react'
import type { ReactNode } from 'react'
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
  ['trade_alerts.spx_0dte_rev_cross', 'SPX 0DTE Rev Cross'],
  ['trade_alerts.spx_0dte_rev_div', 'SPX 0DTE Rev Divergence'],
  ['trade_alerts.nwc', 'Noteworthy Candle (NWC)'],
  ['trade_alerts.successive_pivots', 'Successive Pivots (3HL/3LH)'],
  ['trade_alerts.hrev', 'h-Pattern Reversal (HREV)'],
  ['trade_alerts.wyckswp', 'Wyckoff Spring/Upthrust'],
  ['trade_alerts.qm', 'Quasimodo (QM)'],
  ['trade_alerts.lrctag', 'Linear Regression Channel Tag (LRCTAG)'],
  ['trade_alerts.htfpvtswp', 'HTF Pivot Sweep (HTFPVTSWP)'],
  ['trade_alerts.adzx', 'Weighted/Unweighted AD Cross (ADZX)'],
  ['trade_alerts.trc', 'Trend Regime Change (TRC)'],
  ['trade_alerts.conf', 'Confluence Alerts'],
  ['trade_alerts.ibfx', 'IB-Related Forecast Alerts'],
  ['trade_alerts.vwbr', 'VWAP Band Reversal (VWBR)'],
  ['trade_alerts.klx', 'Key-Level Cross (KLX)'],
  ['native_alerts.prior_rth_failed_breakout', 'Native Alerts'],
  ['trade_alerts.manual', 'Manual TV Alerts'],
]

// Range-bias per-ticker mutes: a plain on/off per futures root, ANDed with the per-TF/HTF
// toggle (a notification fires only when BOTH its ticker AND its TF are on). Matches
// RANGE_BIAS_TICKERS in schemas/notifications.py.
const RANGE_BIAS_TICKERS = ['MNQ', 'MES', 'MGC', 'MCL'] as const

// Range-bias flips (range-bias.pine RBFLIP): one toggle per alerted TF. Event ids match
// RANGE_BIAS_FLIP_EVENTS in schemas/notifications.py. "On" = TTS + push for that TF.
const RANGE_BIAS_FLIP_EVENTS: Array<[string, string]> = [
  ['trade_alerts.range_bias_flip_1m', '1m'],
  ['trade_alerts.range_bias_flip_3m', '3m'],
  ['trade_alerts.range_bias_flip_5m', '5m'],
  ['trade_alerts.range_bias_flip_15m', '15m'],
  ['trade_alerts.range_bias_flip_60m', '60m'],
  ['trade_alerts.range_bias_flip_120m', '120m'],
  ['trade_alerts.range_bias_flip_240m', '240m'],
]

// Range-bias aligned entry-flips (range-bias.pine RBALIGN): one toggle per HTF range whose
// direction an entry-TF flip aligned into. Event ids match RANGE_BIAS_ALIGN_EVENTS in
// schemas/notifications.py. "On" = TTS + push for that HTF range.
const RANGE_BIAS_ALIGN_EVENTS: Array<[string, string]> = [
  ['trade_alerts.range_bias_align_240m', '240m'],
  ['trade_alerts.range_bias_align_120m', '120m'],
  ['trade_alerts.range_bias_align_60m', '60m'],
  ['trade_alerts.range_bias_align_30m', '30m'],
]

// Value-area tags (volume-profile-hd.pine PDVATAG/ONVATAG): one toggle per source; the tagged
// side (VAH/VAL) rides in the payload and only shapes the spoken phrase. Event ids match
// EVENT_DEFAULTS in schemas/notifications.py. "On" = TTS + push.
const VALUE_AREA_TAG_EVENTS: Array<[string, string]> = [
  ['trade_alerts.pdvatag', 'Prior-day VA tag'],
  ['trade_alerts.onvatag', 'Prior-ON VA tag'],
]

// Per-event caveat shown as an InfoTip beside the event label: these sources only
// push above a TF threshold (the indicator stamps the push token itself), so the
// toggle is a master on/off but lower timeframes stay TTS-only.
const EVENT_PUSH_TF_NOTE: Record<string, string> = {
  'trade_alerts.nwc': 'Push for 15m TF and higher',
  'trade_alerts.successive_pivots': 'Push for 15m TF and higher',
  'trade_alerts.wyckswp': 'Push for 1H TF and higher',
}

const MIN_CONFLUENCE_INFO =
  'Only announce a level cross when at least this many watched levels sit within the '
  + 'confluence distance of each other — so you hear about genuine confluences, not every '
  + 'single level touch. 1 = announce every cross (no confluence required). These key levels '
  + 'are ALWAYS announced on a cross, regardless of this setting: Prior RTH High, Prior RTH '
  + 'Low, Overnight High, and Overnight Low.'

const MANUAL_PUSH_INFO =
  'These TTS + push settings are the DEFAULT for manual TV alerts. Add a P1, P1!, '
  + 'or P2 token to the alert message to OVERRIDE them — it pushes at that priority '
  + 'even when Push is off. P1 = standard (silenced during quiet hours), P1! = bypasses '
  + 'quiet hours, P2 = emergency (repeats until acknowledged). With no token, the alert '
  + 'pushes at the priority above only when Push is on.'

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

// Level-cross rows, grouped into the four collapsible sub-sections. Event ids match
// schemas/notifications.py LEVEL_CROSS_MAP (MA names lower-cased, vwap_<period>[_u1|_l1]).
const LEVEL_CROSS_KEY_LEVELS: Array<[string, string]> = [
  ['level_cross.prior_rth_high', 'Prior RTH High'],
  ['level_cross.prior_halfback', 'Prior RTH Halfback'],
  ['level_cross.prior_rth_low', 'Prior RTH Low'],
  ['level_cross.on_high', 'Overnight High'],
  ['level_cross.on_low', 'Overnight Low'],
  ['level_cross.settlement', 'Settlement'],
]

const LEVEL_CROSS_MOVING_AVGS: Array<[string, string]> = [
  ['level_cross.d5sma', 'D5 SMA'],
  ['level_cross.d8ema', 'D8 EMA'],
  ['level_cross.d21ema', 'D21 EMA'],
  ['level_cross.d50sma', 'D50 SMA'],
  ['level_cross.d200sma', 'D200 SMA'],
]

const LEVEL_CROSS_VOLUME_PROFILE: Array<[string, string]> = [
  ['level_cross.poc', 'Composite POC'],
  ['level_cross.vah', 'Composite VAH'],
  ['level_cross.val', 'Composite VAL'],
  ['level_cross.composite_hvn1', 'Composite HVN 1'],
  ['level_cross.composite_lvn1', 'Composite LVN 1'],
  ['level_cross.session_poc', 'Session POC'],
  ['level_cross.session_vah', 'Session VAH'],
  ['level_cross.session_val', 'Session VAL'],
  ['level_cross.prior_poc', 'Prior POC'],
  ['level_cross.prior_vah', 'Prior VAH'],
  ['level_cross.prior_val', 'Prior VAL'],
]

const VWAP_PERIODS: Array<[string, string]> = [
  ['d', 'Daily'],
  ['w', 'Weekly'],
  ['m', 'Monthly'],
  ['q', 'Quarterly'],
  ['y', 'Yearly'],
]

const vwapRows = ([p, label]: [string, string]): Array<[string, string]> => [
  [`level_cross.vwap_${p}`, `${label} VWAP`],
  [`level_cross.vwap_${p}_u1`, `${label} VWAP +1σ`],
  [`level_cross.vwap_${p}_l1`, `${label} VWAP −1σ`],
]

// 2-Day sits between Daily and Weekly (it's a short-horizon VWAP, closest to Daily).
const LEVEL_CROSS_VWAPS: Array<[string, string]> = [
  ...VWAP_PERIODS.filter(([p]) => p === 'd').flatMap(vwapRows),
  ['level_cross.vwap_2d', '2-Day VWAP'],
  ...VWAP_PERIODS.filter(([p]) => p !== 'd').flatMap(vwapRows),
]

// Indicator-detected crosses (moving-averages.pine webhooks), not native price-vs-level
// crosses — the proximity band above doesn't apply to them. Event ids match
// INDICATOR_LEVEL_CROSS_EVENTS in schemas/notifications.py.
const LEVEL_CROSS_INDICATOR: Array<[string, string]> = [
  ['level_cross.ema_cross_5m', '5m Golden/Death Cross'],
  ['level_cross.spx_ema21_tag', '5m SPX 21 EMA Tag'],
]

const LEVEL_CROSS_GROUPS: Array<[string, Array<[string, string]>]> = [
  ['Key Levels', LEVEL_CROSS_KEY_LEVELS],
  ['Moving Averages', LEVEL_CROSS_MOVING_AVGS],
  ['Volume Profile', LEVEL_CROSS_VOLUME_PROFILE],
  ['VWAPs', LEVEL_CROSS_VWAPS],
  ['Indicator Events', LEVEL_CROSS_INDICATOR],
]

const DEFAULT_EVENT: EventNotify = { tts: true, push: false, push_priority: 'waking' }

// The fields MessageCard renders (shared by Scheduled + Random messages).
type MsgCommon = { id: string; name: string; message: string; voice: VoiceRole; enabled: boolean }

// Scheduled messages render in ascending time-of-day order (zero-padded HH:MM sorts lexically).
const sortRules = (rules: CustomRule[]): CustomRule[] =>
  [...rules].sort((a, b) => a.condition.time.localeCompare(b.condition.time))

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
  const [phoneticDefaults, setPhoneticDefaults] = useState<PhoneticDefaults | null>(null)
  const [draft, setDraft] = useState<CustomRule | null>(null)
  const [randomDraft, setRandomDraft] = useState<RandomMessage | null>(null)
  const [pendingDelete, setPendingDelete] = useState<{ name: string; confirm: () => void } | null>(
    null,
  )
  const [loading, setLoading] = useState(true)
  // Mirror of the latest local config so blur-triggered flushes read fresh state
  // without threading the value through every input handler.
  const configRef = useRef<NotificationsConfig | null>(null)
  const { status, saveNow, saveDebounced } = useAutoSave(
    (cfg: NotificationsConfig) => api.updateNotificationsConfig(cfg),
  )

  const load = () => {
    Promise.all([api.getNotificationsConfig(), api.getPhoneticDefaults()])
      .then(([cfg, defs]) => {
        const clone = JSON.parse(JSON.stringify(cfg)) as NotificationsConfig
        configRef.current = clone
        setConfig(clone)
        setPhoneticDefaults(defs)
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
    const cur = configRef.current
    if (!cur) return
    // Re-sort on blur so an edited rule time slots into chronological order.
    const sorted = { ...cur, custom_rules: sortRules(cur.custom_rules) }
    setLocal(sorted)
    saveNow(sorted)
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

  type RangeBiasGroup = 'flip' | 'align'
  const tickerKey = (g: RangeBiasGroup) =>
    g === 'flip' ? 'range_bias_flip_tickers' : 'range_bias_align_tickers'
  const getTicker = (g: RangeBiasGroup, tk: string): boolean => config[tickerKey(g)]?.[tk] ?? true
  const setTicker = (g: RangeBiasGroup, tk: string, v: boolean) => {
    const key = tickerKey(g)
    commit({ ...config, [key]: { ...config[key], [tk]: v } })
  }

  type PhoneticKind = 'phonetics' | 'word_phonetics'
  const editPhonetics = (kind: PhoneticKind, next: Record<string, string>) =>
    setLocal({ ...config, [kind]: next })
  const commitPhonetics = (kind: PhoneticKind, next: Record<string, string>) =>
    commitNow({ ...config, [kind]: next })

  // A new message is a local draft (not persisted) until the operator hits Save — the
  // rest of the page auto-saves, but a half-written message shouldn't. Kept out of
  // `config` so other auto-saves don't flush it prematurely.
  const addMessage = () =>
    setDraft({
      id: crypto.randomUUID(),
      name: '',
      message: '',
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
    })
  const patchDraft = (patch: Partial<CustomRule>) => setDraft((d) => (d ? { ...d, ...patch } : d))
  const patchDraftCondition = (patch: Partial<TimeCondition>) =>
    setDraft((d) => (d ? { ...d, condition: { ...d.condition, ...patch } } : d))
  const saveDraft = () => {
    if (!draft) return
    commitNow({ ...config, custom_rules: sortRules([draft, ...config.custom_rules]) })
    setDraft(null)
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

  const deleteRule = (id: string) =>
    commitNow({ ...config, custom_rules: config.custom_rules.filter((r) => r.id !== id) })

  // Random messages mirror the scheduled-message handlers, minus the time condition.
  const addRandom = () =>
    setRandomDraft({
      id: crypto.randomUUID(),
      name: '',
      message: '',
      voice: 'default',
      qty_per_session: 1,
      enabled: true,
    })
  const patchRandomDraft = (patch: Partial<RandomMessage>) =>
    setRandomDraft((d) => (d ? { ...d, ...patch } : d))
  const saveRandomDraft = () => {
    if (!randomDraft) return
    commitNow({ ...config, random_messages: [randomDraft, ...config.random_messages] })
    setRandomDraft(null)
  }

  const withRandom = (idx: number, patch: Partial<RandomMessage>): NotificationsConfig => ({
    ...config,
    random_messages: config.random_messages.map((m, i) => (i === idx ? { ...m, ...patch } : m)),
  })

  const deleteRandom = (id: string) =>
    commitNow({ ...config, random_messages: config.random_messages.filter((m) => m.id !== id) })

  const renderEventRow = (id: string, label: string) => {
    const ev = getEvent(id)
    const isManual = id === 'trade_alerts.manual'
    return (
      <div key={id} className='flex items-center gap-4 py-1.5'>
        <span className='text-sm flex-1 flex items-center gap-1.5'>
          {label}
          {isManual && <InfoTip text={MANUAL_PUSH_INFO} />}
          {EVENT_PUSH_TF_NOTE[id] && <InfoTip text={EVENT_PUSH_TF_NOTE[id]} />}
        </span>
        {id === 'market.candle_narrative' && (
          <PathTip path='candle_narrative_min_tf'>
            <select
              value={config.candle_narrative_min_tf}
              onChange={(e) =>
                commit({
                  ...config,
                  candle_narrative_min_tf: e.target
                    .value as NotificationsConfig['candle_narrative_min_tf'],
                })}
              title='Finest candle-close TF announced (that TF and coarser fire)'
              className={CTRL_CLS}
            >
              <option value='5m'>5m</option>
              <option value='15m'>15m</option>
              <option value='1h'>1hr</option>
              <option value='4h'>4hr</option>
            </select>
          </PathTip>
        )}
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
          disabled={!ev.push}
          onChange={(v) => setEvent(id, { push_priority: v })}
          path={`events.${id}.push_priority`}
          title={isManual ? 'Default priority — a P1/P1!/P2 message token overrides it' : undefined}
        />
      </div>
    )
  }

  const renderTickerGroup = (g: RangeBiasGroup) => (
    <div className='py-1.5'>
      <div className='flex items-center gap-1.5 mb-2'>
        <span className='text-xs uppercase tracking-wide text-muted-foreground'>Tickers</span>
        <InfoTip text='Master mute per ticker — off silences that ticker entirely (TTS and push), regardless of the timeframe toggles below. A notification fires only when both its ticker and its timeframe are on.' />
      </div>
      <div className='flex flex-wrap gap-x-6 gap-y-2'>
        {RANGE_BIAS_TICKERS.map((tk) => (
          <div key={tk} className='flex items-center gap-1.5'>
            <span className='text-sm'>{tk}</span>
            <Toggle
              checked={getTicker(g, tk)}
              onChange={(v) => setTicker(g, tk, v)}
              path={`${tickerKey(g)}.${tk}`}
            />
          </div>
        ))}
      </div>
      <div className='text-xs uppercase tracking-wide text-muted-foreground mt-3'>Timeframes</div>
    </div>
  )

  const renderEventSection = (
    title: string,
    events: Array<[string, string]>,
    tickerGroup?: RangeBiasGroup,
  ) => (
    <Section title={title} collapsible defaultOpen={false}>
      <Card className='p-4 divide-y divide-border/40'>
        {tickerGroup && renderTickerGroup(tickerGroup)}
        {events.map(([id, label]) => renderEventRow(id, label))}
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
      <Section title='Waking Hours' collapsible defaultOpen={false}>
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
      <Section title='Voices' collapsible defaultOpen={false}>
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

      {/* Scheduled Messages — spoken at a time-of-day condition */}
      <Section
        title='Scheduled Messages'
        collapsible
        defaultOpen={false}
        action={
          <Button size='sm' variant='outline' onClick={addMessage} disabled={!!draft}>
            Add Message
          </Button>
        }
      >
        {config.custom_rules.length === 0 && !draft
          ? <p className='text-sm text-muted-foreground'>No scheduled messages yet.</p>
          : (
            <div className='space-y-3'>
              {draft && (
                <MessageCard
                  key={draft.id}
                  msg={draft}
                  prefix='draft'
                  onEditField={patchDraft}
                  onCommitField={patchDraft}
                  onFlush={() => {}}
                  onDelete={() => setDraft(null)}
                  onSave={saveDraft}
                >
                  <ConditionFields
                    condition={draft.condition}
                    prefix='draft'
                    onCommit={patchDraftCondition}
                    onEdit={patchDraftCondition}
                    onFlush={() => {}}
                  />
                </MessageCard>
              )}
              {config.custom_rules.map((rule, idx) => (
                <MessageCard
                  key={rule.id}
                  msg={rule}
                  prefix={`custom_rules[${idx}]`}
                  onEditField={(p) => setLocal(withRule(idx, p))}
                  onCommitField={(p) => commit(withRule(idx, p))}
                  onFlush={flush}
                  onDelete={() =>
                    setPendingDelete({ name: rule.name, confirm: () => deleteRule(rule.id) })}
                >
                  <ConditionFields
                    condition={rule.condition}
                    prefix={`custom_rules[${idx}]`}
                    onCommit={(p) => commit(withCondition(idx, p))}
                    onEdit={(p) => setLocal(withCondition(idx, p))}
                    onFlush={flush}
                  />
                </MessageCard>
              ))}
            </div>
          )}
      </Section>

      {/* Random Messages — spoken N times at random moments across the session */}
      <Section
        title='Random Messages'
        collapsible
        defaultOpen={false}
        action={
          <Button size='sm' variant='outline' onClick={addRandom} disabled={!!randomDraft}>
            Add Message
          </Button>
        }
      >
        {config.random_messages.length === 0 && !randomDraft
          ? <p className='text-sm text-muted-foreground'>No random messages yet.</p>
          : (
            <div className='space-y-3'>
              {randomDraft && (
                <MessageCard
                  key={randomDraft.id}
                  msg={randomDraft}
                  prefix='draft'
                  onEditField={patchRandomDraft}
                  onCommitField={patchRandomDraft}
                  onFlush={() => {}}
                  onDelete={() => setRandomDraft(null)}
                  onSave={saveRandomDraft}
                >
                  <QtyField
                    value={randomDraft.qty_per_session}
                    prefix='draft'
                    onEdit={(v) => patchRandomDraft({ qty_per_session: v })}
                    onFlush={() => {}}
                  />
                </MessageCard>
              )}
              {config.random_messages.map((msg, idx) => (
                <MessageCard
                  key={msg.id}
                  msg={msg}
                  prefix={`random_messages[${idx}]`}
                  onEditField={(p) => setLocal(withRandom(idx, p))}
                  onCommitField={(p) => commit(withRandom(idx, p))}
                  onFlush={flush}
                  onDelete={() =>
                    setPendingDelete({ name: msg.name, confirm: () => deleteRandom(msg.id) })}
                >
                  <QtyField
                    value={msg.qty_per_session}
                    prefix={`random_messages[${idx}]`}
                    onEdit={(v) => setLocal(withRandom(idx, { qty_per_session: v }))}
                    onFlush={flush}
                  />
                </MessageCard>
              ))}
            </div>
          )}
      </Section>

      <ConfirmDialog
        open={pendingDelete !== null}
        onOpenChange={(o) => {
          if (!o) setPendingDelete(null)
        }}
        title='Delete message?'
        description={`"${pendingDelete?.name || 'This message'}" will be permanently removed.`}
        confirmText='Delete'
        variant='destructive'
        onConfirm={() => {
          pendingDelete?.confirm()
          setPendingDelete(null)
        }}
      />

      {renderEventSection('Trade Alerts', TRADE_ALERT_EVENTS)}
      {renderEventSection('Range Bias Flips', RANGE_BIAS_FLIP_EVENTS, 'flip')}
      {renderEventSection('Range Bias — Aligned Entries', RANGE_BIAS_ALIGN_EVENTS, 'align')}
      {renderEventSection('Value-Area Tags', VALUE_AREA_TAG_EVENTS)}
      {renderEventSection('Trade Lifecycle', LIFECYCLE_EVENTS)}
      {renderEventSection('Market Context', MARKET_EVENTS)}

      {/* Level Crosses — proximity band + four collapsible sub-sections */}
      <Section title='Level Crosses' collapsible defaultOpen={false}>
        <Card className='p-4 space-y-4'>
          <div className='flex items-center gap-2 flex-wrap text-sm'>
            <span>Notify when price is within</span>
            <PathTip path='level_cross_within_pts'>
              <input
                type='number'
                min={1}
                step={1}
                value={config.level_cross_within_pts}
                onChange={(e) =>
                  setLocal({ ...config, level_cross_within_pts: Number(e.target.value) })}
                onBlur={flush}
                onKeyDown={blurOnEnter}
                className={`${CTRL_CLS} w-20`}
              />
            </PathTip>
            <span>pts*</span>
          </div>
          <div className='flex items-center gap-2 flex-wrap text-sm'>
            <span>Notify cooldown</span>
            <PathTip path='level_cross_cooldown_min'>
              <input
                type='number'
                min={0}
                step={1}
                value={config.level_cross_cooldown_min}
                onChange={(e) =>
                  setLocal({ ...config, level_cross_cooldown_min: Number(e.target.value) })}
                onBlur={flush}
                onKeyDown={blurOnEnter}
                className={`${CTRL_CLS} w-20`}
              />
            </PathTip>
            <span>minutes (per level; 0 = off) unless price moves</span>
            <PathTip path='level_cross_cooldown_move_pts'>
              <input
                type='number'
                min={0}
                step={1}
                value={config.level_cross_cooldown_move_pts}
                onChange={(e) =>
                  setLocal({ ...config, level_cross_cooldown_move_pts: Number(e.target.value) })}
                onBlur={flush}
                onKeyDown={blurOnEnter}
                className={`${CTRL_CLS} w-20`}
              />
            </PathTip>
            <span>pts*</span>
          </div>
          <div className='flex items-center gap-2 flex-wrap text-sm'>
            <span className='flex items-center gap-1.5'>
              Only announce a confluence of at least
              <InfoTip text={MIN_CONFLUENCE_INFO} />
            </span>
            <PathTip path='level_cross_min_confluence'>
              <input
                type='number'
                min={1}
                step={1}
                value={config.level_cross_min_confluence}
                onChange={(e) =>
                  setLocal({ ...config, level_cross_min_confluence: Number(e.target.value) })}
                onBlur={flush}
                onKeyDown={blurOnEnter}
                className={`${CTRL_CLS} w-20`}
              />
            </PathTip>
            <span>levels within</span>
            <PathTip path='level_cross_confluence_pts'>
              <input
                type='number'
                min={1}
                step={1}
                value={config.level_cross_confluence_pts}
                onChange={(e) =>
                  setLocal({ ...config, level_cross_confluence_pts: Number(e.target.value) })}
                onBlur={flush}
                onKeyDown={blurOnEnter}
                className={`${CTRL_CLS} w-20`}
              />
            </PathTip>
            <span>pts*</span>
          </div>
          <div className='flex items-center gap-3'>
            <Toggle
              checked={config.level_cross_include_price_in_tts}
              onChange={(v) => commit({ ...config, level_cross_include_price_in_tts: v })}
              path='level_cross_include_price_in_tts'
            />
            <Label path='level_cross_include_price_in_tts'>Include prices in TTS</Label>
          </div>
          <p className='text-xs text-muted-foreground'>* MNQ points; MES automatically adjusted.</p>
          {LEVEL_CROSS_GROUPS.map(([title, events]) => (
            <SubSection key={title} title={title}>
              <div className='divide-y divide-border/40'>
                {events.map(([id, label]) => renderEventRow(id, label))}
              </div>
            </SubSection>
          ))}
        </Card>
      </Section>

      {/* Pronunciations — editable TTS overrides, merged over server defaults */}
      <Section title='Pronunciations' collapsible defaultOpen={false}>
        <Card className='p-4 space-y-5'>
          <p className='text-xs text-muted-foreground'>
            How TTS speaks acronyms and words. Edits override the built-in defaults; an acronym with
            no entry is spelled out letter by letter.
          </p>
          <PhoneticsTable
            title='Acronyms'
            keyPlaceholder='ACRONYM'
            upper
            defaults={phoneticDefaults?.acronyms ?? {}}
            overrides={config.phonetics}
            pathPrefix='phonetics'
            onEdit={(next) => editPhonetics('phonetics', next)}
            onCommit={(next) => commitPhonetics('phonetics', next)}
            onFlush={flush}
          />
          <PhoneticsTable
            title='Words'
            keyPlaceholder='word'
            defaults={phoneticDefaults?.words ?? {}}
            overrides={config.word_phonetics}
            pathPrefix='word_phonetics'
            onEdit={(next) => editPhonetics('word_phonetics', next)}
            onCommit={(next) => commitPhonetics('word_phonetics', next)}
            onFlush={flush}
          />
        </Card>
      </Section>
    </div>
  )
}

// Collapsible sub-group inside a Section (lighter heading, default open).
function SubSection({ title, children }: { title: string; children: ReactNode }) {
  const [open, setOpen] = useState(true)
  return (
    <div className='border-t border-border/40 pt-3 first:border-t-0 first:pt-0'>
      <button
        type='button'
        onClick={() => setOpen((o) => !o)}
        className='flex items-center gap-2 text-sm font-medium hover:text-foreground/80 cursor-pointer'
      >
        <ChevronDown size={14} className={open ? '' : '-rotate-90'} />
        {title}
      </button>
      {open && <div className='mt-2'>{children}</div>}
    </div>
  )
}

// Editable pronunciation table: default entries (revert-able) + custom overrides + an
// add row. Edits write the whole override map back via onEdit/onCommit (merge-over is
// resolved server-side against the built-in defaults).
function PhoneticsTable(
  { title, keyPlaceholder, upper, defaults, overrides, pathPrefix, onEdit, onCommit, onFlush }: {
    title: string
    keyPlaceholder: string
    upper?: boolean
    defaults: Record<string, string>
    overrides: Record<string, string>
    pathPrefix: string
    onEdit: (next: Record<string, string>) => void
    onCommit: (next: Record<string, string>) => void
    onFlush: () => void
  },
) {
  const [newKey, setNewKey] = useState('')
  const [newVal, setNewVal] = useState('')
  const [adding, setAdding] = useState(false)

  const omit = (k: string): Record<string, string> => {
    const next = { ...overrides }
    delete next[k]
    return next
  }
  const normKey = (k: string) => (upper ? k.toUpperCase() : k.toLowerCase()).trim()
  const saveEntry = () => {
    const k = normKey(newKey)
    if (!k) return
    onCommit({ ...overrides, [k]: newVal })
    setNewKey('')
    setNewVal('')
    setAdding(false)
  }

  const defaultKeys = Object.keys(defaults)
  const extraKeys = Object.keys(overrides).filter((k) => !(k in defaults))

  const valueRow = (k: string, custom: boolean) => (
    <div key={k} className='flex items-center gap-2'>
      <span className={`w-32 font-mono text-xs ${custom ? '' : 'text-muted-foreground'}`}>{k}</span>
      <PathTip path={`${pathPrefix}.${k}`}>
        <input
          value={overrides[k] ?? defaults[k]}
          onChange={(e) => onEdit({ ...overrides, [k]: e.target.value })}
          onBlur={onFlush}
          onKeyDown={blurOnEnter}
          className={`${CTRL_CLS} flex-1`}
        />
      </PathTip>
      {custom
        ? (
          <button
            type='button'
            onClick={() => onCommit(omit(k))}
            title='Delete'
            className='text-red-600 hover:text-red-700 p-1 cursor-pointer'
          >
            <Trash2 size={14} />
          </button>
        )
        : (
          <button
            type='button'
            onClick={() => onCommit(omit(k))}
            disabled={!(k in overrides)}
            title={k in overrides ? 'Reset to default' : 'Default'}
            className='text-muted-foreground hover:text-foreground disabled:opacity-30 p-1 cursor-pointer'
          >
            <RotateCcw size={14} />
          </button>
        )}
    </div>
  )

  return (
    <div className='space-y-2'>
      <div className='flex items-center justify-between'>
        <h4 className='text-sm font-medium'>{title}</h4>
        {!adding && (
          <Button size='sm' variant='outline' onClick={() => setAdding(true)}>
            Add
          </Button>
        )}
      </div>
      <div className='space-y-1'>
        {defaultKeys.map((k) => valueRow(k, false))}
        {extraKeys.map((k) => valueRow(k, true))}
      </div>
      {adding && (
        <div className='flex items-center gap-2 pt-1'>
          <input
            value={newKey}
            onChange={(e) => setNewKey(e.target.value)}
            placeholder={keyPlaceholder}
            className={`${CTRL_CLS} w-32 font-mono`}
          />
          <input
            value={newVal}
            onChange={(e) => setNewVal(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') saveEntry()
            }}
            placeholder='spoken as…'
            className={`${CTRL_CLS} flex-1`}
          />
          <Button size='sm' onClick={saveEntry} disabled={!normKey(newKey)}>
            <Check size={14} className='mr-1' />
            Save
          </Button>
        </div>
      )}
    </div>
  )
}

// Shared card for a Scheduled or Random message: header + Name/Message/Voice, with the
// type-specific bottom section (time condition or qty) passed as children.
function MessageCard(
  { msg, prefix, onEditField, onCommitField, onFlush, onDelete, onSave, children }: {
    msg: MsgCommon
    prefix: string
    onEditField: (patch: Partial<MsgCommon>) => void
    onCommitField: (patch: Partial<MsgCommon>) => void
    onFlush: () => void
    onDelete: () => void
    onSave?: () => void
    children: ReactNode
  },
) {
  const isDraft = !!onSave
  // Existing messages start collapsed; a new draft opens so it can be filled in.
  const [open, setOpen] = useState(isDraft)
  return (
    <Card className={isDraft ? 'overflow-hidden ring-1 ring-emerald-500/60' : 'overflow-hidden'}>
      <div className='flex items-center gap-3 p-3 bg-muted/30'>
        <button
          type='button'
          onClick={() =>
            setOpen((o) => !o)}
          className='text-muted-foreground hover:text-foreground'
          title={open ? 'Collapse' : 'Expand'}
        >
          <ChevronDown size={16} className={open ? '' : '-rotate-90'} />
        </button>
        <Toggle
          checked={msg.enabled}
          onChange={(v) => onCommitField({ enabled: v })}
          path={`${prefix}.enabled`}
        />
        <span className='font-medium text-sm flex-1'>
          {msg.name || (isDraft ? 'New message' : 'Untitled message')}
        </span>
        {isDraft && (
          <Button size='sm' onClick={onSave}>
            <Check size={14} className='mr-1' />
            Save
          </Button>
        )}
        <button
          type='button'
          onClick={onDelete}
          className='text-red-600 hover:text-red-700 hover:bg-red-500/10 rounded p-1'
          title={isDraft ? 'Discard' : 'Delete message'}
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
                value={msg.name}
                onChange={(e) => onEditField({ name: e.target.value })}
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
                value={msg.message}
                onChange={(e) => onEditField({ message: e.target.value })}
                onBlur={onFlush}
                rows={2}
                className={`${CTRL_CLS} flex-1 resize-y`}
              />
            </PathTip>
          </div>
          <div className='flex items-center gap-2'>
            <Label path={`${prefix}.voice`} className='w-24 text-sm text-muted-foreground'>
              Voice
            </Label>
            <PathTip path={`${prefix}.voice`}>
              <select
                value={msg.voice}
                onChange={(e) => onCommitField({ voice: e.target.value as VoiceRole })}
                className={CTRL_CLS}
              >
                {VOICE_ROLES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
              </select>
            </PathTip>
          </div>
          {children}
        </div>
      )}
    </Card>
  )
}

function ConditionFields(
  { condition, prefix, onCommit, onEdit, onFlush }: {
    condition: TimeCondition
    prefix: string
    onCommit: (patch: Partial<TimeCondition>) => void
    onEdit: (patch: Partial<TimeCondition>) => void
    onFlush: () => void
  },
) {
  return (
    <div className='space-y-2 border-t pt-3'>
      <div className='flex items-center gap-2 flex-wrap'>
        <span className='text-sm text-muted-foreground'>Condition</span>
        <span className='text-sm'>Time of day</span>
        <PathTip path={`${prefix}.condition.time`}>
          <input
            type='time'
            value={condition.time}
            onChange={(e) => onEdit({ time: e.target.value })}
            onBlur={onFlush}
            onKeyDown={blurOnEnter}
            className={CTRL_CLS}
          />
        </PathTip>
      </div>
      <div className='flex items-center gap-1.5 flex-wrap'>
        {DAYS.map((day) => {
          const active = condition.days.includes(day)
          return (
            <button
              key={day}
              type='button'
              onClick={() =>
                onCommit({
                  days: active
                    ? condition.days.filter((d) => d !== day)
                    : [...condition.days, day],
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
              checked={condition.skip_holidays}
              onChange={(e) => onCommit({ skip_holidays: e.target.checked })}
              className='h-4 w-4'
            />
          </PathTip>
          Skip holidays
        </label>
        <label className='flex items-center gap-1.5 text-sm'>
          <PathTip path={`${prefix}.condition.early_close_only`}>
            <input
              type='checkbox'
              checked={condition.early_close_only}
              onChange={(e) => onCommit({ early_close_only: e.target.checked })}
              className='h-4 w-4'
            />
          </PathTip>
          Early-close only
        </label>
        <label className='flex items-center gap-1.5 text-sm'>
          <PathTip path={`${prefix}.condition.skip_early_close`}>
            <input
              type='checkbox'
              checked={condition.skip_early_close}
              onChange={(e) => onCommit({ skip_early_close: e.target.checked })}
              className='h-4 w-4'
            />
          </PathTip>
          Skip early-close
        </label>
      </div>
    </div>
  )
}

function QtyField(
  { value, prefix, onEdit, onFlush }: {
    value: number
    prefix: string
    onEdit: (v: number) => void
    onFlush: () => void
  },
) {
  return (
    <div className='flex items-center gap-2 border-t pt-3'>
      <Label path={`${prefix}.qty_per_session`} className='text-sm text-muted-foreground'>
        Qty per session
      </Label>
      <PathTip path={`${prefix}.qty_per_session`}>
        <input
          type='number'
          min={1}
          step={1}
          value={value}
          onChange={(e) => onEdit(Math.max(1, Math.floor(Number(e.target.value) || 1)))}
          onBlur={onFlush}
          onKeyDown={blurOnEnter}
          className={`${CTRL_CLS} w-20`}
        />
      </PathTip>
      <span className='text-xs text-muted-foreground'>
        random times during the RTH session
      </span>
    </div>
  )
}
