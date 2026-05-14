import { api } from '@/api/client'
import type { Position } from '@/types/position'
import {
  type CandlestickData,
  CandlestickSeries,
  ColorType,
  createChart,
  type IChartApi,
  type IPriceLine,
  type ISeriesApi,
  LineSeries,
  LineStyle,
  type Time,
} from 'lightweight-charts'
import { memo, useCallback, useEffect, useRef, useState } from 'react'

type LevelMode = 'rth' | 'on'

/** Build ISO timestamp for 15:00 PT on a given date, with correct DST offset. */
function rthLevelCutoff(dateStr: string): string {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/Los_Angeles',
    timeZoneName: 'longOffset',
  }).formatToParts(new Date(`${dateStr}T12:00:00`))
  const offset = parts.find((p) => p.type === 'timeZoneName')?.value ?? 'GMT-07:00'
  return `${dateStr}T15:00:00${offset.replace('GMT', '')}`
}

// ── Helpers ──────────────────────────────────────────────────────────────────

/** Convert any ISO timestamp to UTC epoch seconds for lightweight-charts */
function toChartTime(isoString: string): number {
  return Math.floor(new Date(isoString).getTime() / 1000)
}

interface CandleInfo {
  time: number
  high: number
  low: number
}

/**
 * Snap a trade event to the best matching candle.
 * For exits: prefer the candle whose price range contains the exit price
 * (looking backward from the timestamp). Falls back to nearest-time snap.
 * Returns epoch unchanged if no match within tolerance (off-chart handling).
 */
function snapToCandle(
  epoch: number,
  candles: CandleInfo[],
  price?: number,
): number {
  if (candles.length === 0) return epoch
  const MAX_SNAP_SECONDS = 5 * 60

  // If we have a price, find the last candle before/at the timestamp whose range contains the price
  if (price !== undefined) {
    let bestPriceMatch: number | null = null
    for (let i = candles.length - 1; i >= 0; i--) {
      const c = candles[i]
      if (c.time > epoch + MAX_SNAP_SECONDS) continue
      if (c.time < epoch - MAX_SNAP_SECONDS * 6) break // don't look back more than 30 min
      if (price >= c.low && price <= c.high) {
        // This candle's range contains the exit price — use the one closest to the timestamp
        if (
          bestPriceMatch === null
          || Math.abs(c.time - epoch) < Math.abs(bestPriceMatch - epoch)
        ) {
          bestPriceMatch = c.time
        }
      }
    }
    if (bestPriceMatch !== null) return bestPriceMatch
  }

  // Fallback: nearest candle by time within tolerance
  let best = candles[0].time
  let bestDist = Math.abs(epoch - best)
  for (const c of candles) {
    const dist = Math.abs(c.time - epoch)
    if (dist < bestDist) {
      best = c.time
      bestDist = dist
    }
    if (c.time > epoch) break
  }
  return bestDist <= MAX_SNAP_SECONDS ? best : epoch
}

// ── Label hover state ────────────────────────────────────────────────────────

interface LabelRect {
  x: number
  y: number
  w: number
  h: number
  text: string
  color: string
  position: 'above' | 'below'
}

// ── KDL + VPL Level Colors ───────────────────────────────────────────────────

const LEVEL_COLORS: Record<string, { color: string; dashed?: boolean }> = {
  // KDL
  prior_rth_high: { color: '#00e676' },
  prior_rth_low: { color: '#ef5350' },
  settlement: { color: '#800000' },
  prior_halfback: { color: '#2962FF' },
  on_high: { color: '#00e676', dashed: true },
  on_low: { color: '#ef5350', dashed: true },
  prior_rth_close: { color: '#787b86' },
  prior_rth_open: { color: '#787b86', dashed: true },
  // VPL
  vah: { color: '#00e676' },
  poc: { color: '#555555' },
  val: { color: '#9c27b0' },
}

const LEVEL_DISPLAY_NAMES: Record<string, string> = {
  prior_rth_high: 'Prior RTH High',
  prior_rth_low: 'Prior RTH Low',
  settlement: 'Settlement',
  prior_halfback: 'Halfback',
  on_high: 'ON High',
  on_low: 'ON Low',
  prior_rth_close: 'Prior RTH Close',
  prior_rth_open: 'Prior RTH Open',
  vah: 'VAH',
  poc: 'POC',
  val: 'VAL',
}

/** Sources affected by the RTH/ON level toggle (batch at ~15:00-15:05 PT) */
const TOGGLE_SOURCE_PARAM = 'KDL,VPL'

/** Draw KDL+VPL level price lines, returning refs for later removal */
function drawToggleLevels(
  series: ISeriesApi<'Candlestick'>,
  levels: Array<
    { name: string; price: number; display_name?: string | null; timestamp?: string | null }
  >,
): IPriceLine[] {
  return levels.map((level) => {
    const style = getLevelStyle(level.name)
    const displayName = LEVEL_DISPLAY_NAMES[level.name] ?? level.display_name ?? level.name
    const dateSuffix = level.timestamp
      ? ` ${
        new Date(level.timestamp).toLocaleDateString('en-US', {
          month: '2-digit',
          day: '2-digit',
          timeZone: 'America/Los_Angeles',
        })
      }`
      : ''
    return series.createPriceLine({
      price: level.price,
      color: style.color,
      lineWidth: 1,
      lineStyle: style.lineStyle,
      axisLabelVisible: true,
      title: displayName + dateSuffix,
    })
  })
}

function getLevelStyle(name: string): { color: string; lineStyle: LineStyle } {
  const style = LEVEL_COLORS[name]
  if (style) {
    return {
      color: style.color,
      lineStyle: style.dashed ? LineStyle.Dashed : LineStyle.Solid,
    }
  }
  return { color: '#9CA3AF', lineStyle: LineStyle.Solid }
}

// ── Gap overlay drawing ─────────────────────────────────────────────────────

interface GapAnnotation {
  top: number
  bottom: number
  filled: boolean
}

function drawGap(
  ctx: CanvasRenderingContext2D,
  series: ISeriesApi<'Candlestick'>,
  gap: GapAnnotation | null,
) {
  if (!gap || gap.filled) return
  const topY = series.priceToCoordinate(gap.top)
  const bottomY = series.priceToCoordinate(gap.bottom)
  if (topY === null || bottomY === null) return

  const canvasWidth = ctx.canvas.width / (window.devicePixelRatio || 1)
  ctx.save()
  ctx.fillStyle = '#9CA3AF'
  ctx.globalAlpha = 0.12
  ctx.fillRect(0, Math.min(n(topY), n(bottomY)), canvasWidth, Math.abs(n(bottomY) - n(topY)))

  // Subtle border
  ctx.globalAlpha = 0.25
  ctx.strokeStyle = '#9CA3AF'
  ctx.lineWidth = 1
  ctx.setLineDash([4, 3])
  ctx.beginPath()
  ctx.moveTo(0, n(topY))
  ctx.lineTo(canvasWidth, n(topY))
  ctx.moveTo(0, n(bottomY))
  ctx.lineTo(canvasWidth, n(bottomY))
  ctx.stroke()

  // Label
  ctx.globalAlpha = 0.5
  ctx.fillStyle = '#9CA3AF'
  ctx.font = '11px sans-serif'
  ctx.textAlign = 'right'
  ctx.textBaseline = 'middle'
  const midY = (n(topY) + n(bottomY)) / 2
  ctx.fillText('Gap', canvasWidth - 8, midY)
  ctx.restore()
}

// ── Trade overlay drawing ────────────────────────────────────────────────────

interface ZoneAnnotation {
  top: number
  bottom: number
  type: 'demand' | 'supply'
  role: 'source' | 'target' // source = FVGREV originated here, target = TP target
  tvid: string
}

interface ExitAnnotation {
  time: number
  price: number
  label: string // full label text
  prefixLabel: string // trade ID + qty portion (uses trade color)
  ptsLabel: string // pts portion (uses exit-specific color)
  ptsColor: string // green/red based on exit P&L
}

interface TradeAnnotation {
  entryTime: number
  entryPrice: number
  exits: ExitAnnotation[]
  color: string
  label: string
  isLong: boolean
  isOpen: boolean
}

/**
 * Custom plugin that draws trade annotations (labels with background, dotted
 * entry→exit lines, arrow markers) directly on the chart canvas.
 */
/** Cast lightweight-charts Coordinate to number for canvas methods */
const n = (coord: unknown): number => coord as number

function drawZones(
  ctx: CanvasRenderingContext2D,
  _chart: IChartApi,
  series: ISeriesApi<'Candlestick'>,
  zones: ZoneAnnotation[],
) {
  const canvasWidth = ctx.canvas.width / (window.devicePixelRatio || 1)

  for (const zone of zones) {
    const topY = series.priceToCoordinate(zone.top)
    const bottomY = series.priceToCoordinate(zone.bottom)
    if (topY === null || bottomY === null) continue

    const isDemand = zone.type === 'demand'
    const isSource = zone.role === 'source'
    const zoneColor = isDemand ? '#22c55e' : '#ef4444'

    ctx.save()
    ctx.fillStyle = zoneColor
    ctx.globalAlpha = isSource ? 0.12 : 0.08
    ctx.fillRect(
      0,
      Math.min(n(topY), n(bottomY)),
      canvasWidth,
      Math.abs(n(bottomY) - n(topY)),
    )

    // Border lines
    ctx.globalAlpha = isSource ? 0.5 : 0.3
    ctx.strokeStyle = zoneColor
    ctx.lineWidth = 1
    ctx.setLineDash(isSource ? [] : [4, 3])
    ctx.beginPath()
    ctx.moveTo(0, n(topY))
    ctx.lineTo(canvasWidth, n(topY))
    ctx.moveTo(0, n(bottomY))
    ctx.lineTo(canvasWidth, n(bottomY))
    ctx.stroke()
    ctx.restore()

    // Zone TVID label centered just above zone
    if (zone.tvid && zone.tvid !== '000000') {
      ctx.save()
      ctx.font = '10px monospace'
      ctx.fillStyle = zoneColor
      ctx.globalAlpha = isSource ? 0.7 : 0.5
      ctx.textAlign = 'center'
      ctx.fillText(zone.tvid, canvasWidth / 2, Math.min(n(topY), n(bottomY)) - 2)
      ctx.restore()
    }
  }
}

function drawTradeOverlay(
  ctx: CanvasRenderingContext2D,
  chart: IChartApi,
  series: ISeriesApi<'Candlestick'>,
  trades: TradeAnnotation[],
) {
  const timeScale = chart.timeScale()
  _labelRects = []

  const canvasWidth = ctx.canvas.width / (window.devicePixelRatio || 1)

  for (const trade of trades) {
    const rawEntryX = timeScale.timeToCoordinate(trade.entryTime as Time)
    const rawEntryY = series.priceToCoordinate(trade.entryPrice)
    if (rawEntryY === null) continue
    const ey = n(rawEntryY)

    // If entry is off-chart (e.g., carryover from prior day), clamp to left edge
    const entryOffChart = rawEntryX === null
    let ex: number
    if (entryOffChart) {
      const hasVisibleExit = trade.exits.some(
        (exit) => series.priceToCoordinate(exit.price) !== null,
      )
      if (!hasVisibleExit && !trade.isOpen) continue
      ex = 10
    } else {
      ex = n(rawEntryX)
    }
    // Use ex/ey as plain numbers from here
    const entryX = ex
    const entryY = ey

    // ── Dotted lines from entry to each exit ──
    for (const exit of trade.exits) {
      const rawExLineX = timeScale.timeToCoordinate(exit.time as Time)
      const rawExLineY = series.priceToCoordinate(exit.price)
      if (rawExLineY === null) continue
      const exLineX = rawExLineX === null ? canvasWidth - 70 : n(rawExLineX)
      const exLineY = n(rawExLineY)

      ctx.save()
      ctx.strokeStyle = exit.ptsColor
      ctx.lineWidth = 1.5
      ctx.setLineDash([4, 3])
      ctx.globalAlpha = 0.6
      ctx.beginPath()
      ctx.moveTo(entryX, entryY)
      ctx.lineTo(exLineX, exLineY)
      ctx.stroke()
      ctx.restore()
    }

    // ── Entry arrow (skip if entry is off-chart) ──
    if (entryOffChart) {
      // Just draw the label, no arrow for off-chart entries
    } else {
      ctx.save()
      ctx.fillStyle = trade.color
      const arrowSize = 7
      ctx.beginPath()
      if (trade.isLong) {
        ctx.moveTo(entryX, entryY)
        ctx.lineTo(entryX - arrowSize, entryY + arrowSize * 1.8)
        ctx.lineTo(entryX + arrowSize, entryY + arrowSize * 1.8)
      } else {
        ctx.moveTo(entryX, entryY)
        ctx.lineTo(entryX - arrowSize, entryY - arrowSize * 1.8)
        ctx.lineTo(entryX + arrowSize, entryY - arrowSize * 1.8)
      }
      ctx.closePath()
      ctx.fill()
      ctx.restore()
    }

    // ── Entry label with background ──
    const entryLabel = entryOffChart ? `← ${trade.label}` : trade.label
    drawLabel(
      ctx,
      entryX,
      entryY,
      entryLabel,
      trade.color,
      trade.isLong ? 'below' : 'above',
    )

    // ── Exit markers and labels ──
    for (const exit of trade.exits) {
      const rawExX = timeScale.timeToCoordinate(exit.time as Time)
      const rawExY = series.priceToCoordinate(exit.price)
      if (rawExY === null) continue

      const exitOffChart = rawExX === null
      const exX = exitOffChart ? canvasWidth - 70 : n(rawExX)
      const exY = n(rawExY)

      // Draw X marker
      ctx.save()
      ctx.strokeStyle = trade.color
      ctx.lineWidth = 2.5
      const xSize = 5
      ctx.beginPath()
      ctx.moveTo(exX - xSize, exY - xSize)
      ctx.lineTo(exX + xSize, exY + xSize)
      ctx.moveTo(exX + xSize, exY - xSize)
      ctx.lineTo(exX - xSize, exY + xSize)
      ctx.stroke()
      ctx.restore()

      if (exit.label) {
        const suffix = exitOffChart ? ' →' : ''
        drawTwoToneLabel(
          ctx,
          exX,
          exY,
          exit.prefixLabel + suffix,
          exit.ptsLabel,
          trade.color,
          exit.ptsColor,
          trade.isLong ? 'above' : 'below',
        )
      }
    }

    // Open trade: dashed line to right edge
    if (trade.isOpen && trade.exits.length === 0) {
      ctx.save()
      ctx.strokeStyle = '#fbbf24'
      ctx.lineWidth = 1
      ctx.setLineDash([3, 3])
      ctx.globalAlpha = 0.5
      ctx.beginPath()
      ctx.moveTo(entryX, entryY)
      ctx.lineTo(ctx.canvas.width - 60, entryY)
      ctx.stroke()
      ctx.restore()
    }
  }

  // Redraw hovered label on top so it's fully visible
  if (_hoveredLabel >= 0 && _hoveredLabel < _labelRects.length) {
    const r = _labelRects[_hoveredLabel]
    drawLabel(
      ctx,
      r.x + r.w / 2,
      r.position === 'above' ? r.y + r.h + 14 : r.y - 14,
      r.text,
      r.color,
      r.position,
      true,
    )
  }
}

/** All label rects from the last draw, for hover detection */
let _labelRects: LabelRect[] = []
let _hoveredLabel: number = -1

function drawLabel(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  text: string,
  color: string,
  position: 'above' | 'below',
  skipRecord?: boolean,
) {
  ctx.save()
  ctx.font = '11px Inter, system-ui, sans-serif'
  ctx.textAlign = 'center'

  const metrics = ctx.measureText(text)
  const padding = 4
  const boxW = metrics.width + padding * 2
  const boxH = 16
  const gap = 14

  const canvasH = ctx.canvas.height / (window.devicePixelRatio || 1)
  const canvasW = ctx.canvas.width / (window.devicePixelRatio || 1)
  let boxY = position === 'above' ? y - gap - boxH : y + gap
  if (boxY < 2) boxY = 2
  if (boxY + boxH > canvasH - 2) boxY = canvasH - boxH - 2
  let bx = x - boxW / 2
  if (bx < 2) bx = 2
  if (bx + boxW > canvasW - 2) bx = canvasW - boxW - 2

  // Record bounding box for hover detection
  if (!skipRecord) {
    _labelRects.push({
      x: bx,
      y: boxY,
      w: boxW,
      h: boxH,
      text,
      color,
      position,
    })
  }

  // Background
  ctx.fillStyle = '#1a1a2e'
  ctx.globalAlpha = 0.85
  ctx.strokeStyle = color
  ctx.lineWidth = 1
  ctx.setLineDash([])
  ctx.beginPath()
  const radius = 3
  ctx.moveTo(bx + radius, boxY)
  ctx.lineTo(bx + boxW - radius, boxY)
  ctx.quadraticCurveTo(bx + boxW, boxY, bx + boxW, boxY + radius)
  ctx.lineTo(bx + boxW, boxY + boxH - radius)
  ctx.quadraticCurveTo(bx + boxW, boxY + boxH, bx + boxW - radius, boxY + boxH)
  ctx.lineTo(bx + radius, boxY + boxH)
  ctx.quadraticCurveTo(bx, boxY + boxH, bx, boxY + boxH - radius)
  ctx.lineTo(bx, boxY + radius)
  ctx.quadraticCurveTo(bx, boxY, bx + radius, boxY)
  ctx.closePath()
  ctx.fill()
  ctx.globalAlpha = 1
  ctx.stroke()

  // Text
  ctx.fillStyle = color
  ctx.textBaseline = 'middle'
  ctx.fillText(text, x, boxY + boxH / 2)
  ctx.restore()
}

/** Draw a label with two text colors: prefix in one color, pts in another */
function drawTwoToneLabel(
  ctx: CanvasRenderingContext2D,
  x: number,
  y: number,
  prefix: string,
  pts: string,
  prefixColor: string,
  ptsColor: string,
  position: 'above' | 'below',
) {
  ctx.save()
  ctx.font = '11px Inter, system-ui, sans-serif'

  const fullText = `${prefix} ${pts}`
  const fullWidth = ctx.measureText(fullText).width
  const prefixWidth = ctx.measureText(prefix + ' ').width
  const padding = 4
  const boxW = fullWidth + padding * 2
  const boxH = 16
  const gap = 14

  const canvasH = ctx.canvas.height / (window.devicePixelRatio || 1)
  const canvasW = ctx.canvas.width / (window.devicePixelRatio || 1)
  let boxY = position === 'above' ? y - gap - boxH : y + gap
  if (boxY < 2) boxY = 2
  if (boxY + boxH > canvasH - 2) boxY = canvasH - boxH - 2
  let bx = x - boxW / 2
  if (bx < 2) bx = 2
  if (bx + boxW > canvasW - 2) bx = canvasW - boxW - 2

  // Record for hover detection
  _labelRects.push({
    x: bx,
    y: boxY,
    w: boxW,
    h: boxH,
    text: fullText,
    color: prefixColor,
    position,
  })

  // Background
  ctx.fillStyle = '#1a1a2e'
  ctx.globalAlpha = 0.85
  ctx.strokeStyle = prefixColor
  ctx.lineWidth = 1
  ctx.setLineDash([])
  ctx.beginPath()
  const radius = 3
  ctx.moveTo(bx + radius, boxY)
  ctx.lineTo(bx + boxW - radius, boxY)
  ctx.quadraticCurveTo(bx + boxW, boxY, bx + boxW, boxY + radius)
  ctx.lineTo(bx + boxW, boxY + boxH - radius)
  ctx.quadraticCurveTo(bx + boxW, boxY + boxH, bx + boxW - radius, boxY + boxH)
  ctx.lineTo(bx + radius, boxY + boxH)
  ctx.quadraticCurveTo(bx, boxY + boxH, bx, boxY + boxH - radius)
  ctx.lineTo(bx, boxY + radius)
  ctx.quadraticCurveTo(bx, boxY, bx + radius, boxY)
  ctx.closePath()
  ctx.fill()
  ctx.globalAlpha = 1
  ctx.stroke()

  // Two-tone text
  ctx.textBaseline = 'middle'
  ctx.textAlign = 'left'
  const textX = bx + padding
  const textY = boxY + boxH / 2

  ctx.fillStyle = prefixColor
  ctx.fillText(prefix + ' ', textX, textY)

  ctx.fillStyle = ptsColor
  ctx.fillText(pts, textX + prefixWidth, textY)

  ctx.restore()
}

// ── Component ────────────────────────────────────────────────────────────────

interface PriceActionChartProps {
  ticker: string
  date: string
  closedTrades: Position[]
  openTrades: Position[]
  carriedOverTrades: Position[]
  backtestRunId?: string
  onPrevDay?: () => void
  onNextDay?: () => void // undefined = no forward (today)
}

export const PriceActionChart = memo(function PriceActionChart({
  ticker,
  date,
  closedTrades,
  openTrades,
  carriedOverTrades,
  onPrevDay,
  onNextDay,
}: PriceActionChartProps) {
  const containerRef = useRef<HTMLDivElement>(null)
  const chartRef = useRef<IChartApi | null>(null)
  const seriesRef = useRef<ISeriesApi<'Candlestick'> | null>(null)
  const overlayRef = useRef<HTMLCanvasElement | null>(null)
  const tradesRef = useRef<TradeAnnotation[]>([])
  const zonesRef = useRef<ZoneAnnotation[]>([])
  const gapRef = useRef<GapAnnotation | null>(null)
  const candleInfosRef = useRef<CandleInfo[]>([])
  const redrawRef = useRef<(() => void) | null>(null)
  const closedTradesRef = useRef(closedTrades)
  const openTradesRef = useRef(openTrades)
  const carriedOverTradesRef = useRef(carriedOverTrades)
  const kdlLinesRef = useRef<IPriceLine[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [empty, setEmpty] = useState(false)
  const [levelMode, setLevelMode] = useState<LevelMode>('rth')

  // Build trade annotations from current trades and candle data.
  // Called by the trade effect and after candle data loads.
  const updateTradeAnnotations = useCallback(
    async (trades: {
      closed: Position[]
      open: Position[]
      carryover: Position[]
    }) => {
      const candleInfos = candleInfosRef.current
      if (candleInfos.length === 0) return

      const annotations: TradeAnnotation[] = []
      const allTrades = [
        ...trades.closed.map((t) => ({ ...t, _type: 'closed' as const })),
        ...trades.open.map((t) => ({ ...t, _type: 'open' as const })),
        ...trades.carryover.map((t) => ({ ...t, _type: 'carryover' as const })),
      ]

      for (const trade of allTrades) {
        if (!trade.opened_at) continue
        const isWin = trade.pnl_dollars >= 0
        const isLong = trade.direction === 'long'
        const source = trade.trade_alert?.source ?? (trade.manual ? 'Manual' : 'Unknown')
        const dir = isLong ? 'L' : 'S'
        const typeTag = trade._type === 'carryover'
          ? ' CO'
          : trade._type === 'open'
          ? ' OPEN'
          : ''
        const idPrefix = trade.id.slice(0, 8)
        const color = trade._type === 'open' ? '#fbbf24' : isWin ? '#00e676' : '#ff1744'

        const exitAnnotations: ExitAnnotation[] = []
        const allExits = trade.exits ?? trade.partial_exits ?? []

        if (allExits.length > 0) {
          for (const exit of allExits) {
            if (!exit.closed_at) continue
            const prefix = `${idPrefix} ${exit.quantity}x`
            const pts = `${exit.points >= 0 ? '+' : ''}${exit.points.toFixed(1)}pts`
            exitAnnotations.push({
              time: snapToCandle(
                toChartTime(exit.closed_at),
                candleInfos,
                exit.exit_price,
              ),
              price: exit.exit_price,
              label: `${prefix} ${pts}`,
              prefixLabel: prefix,
              ptsLabel: pts,
              ptsColor: exit.points >= 0 ? '#00e676' : '#ff1744',
            })
          }
        } else if (trade.closed_at && trade.exit_price) {
          const prefix = `${idPrefix} ${trade.initial_quantity}x`
          const pts = `${trade.points >= 0 ? '+' : ''}${trade.points.toFixed(1)}pts`
          exitAnnotations.push({
            time: snapToCandle(
              toChartTime(trade.closed_at),
              candleInfos,
              trade.exit_price,
            ),
            price: trade.exit_price,
            label: `${prefix} ${pts}`,
            prefixLabel: prefix,
            ptsLabel: pts,
            ptsColor: trade.points >= 0 ? '#00e676' : '#ff1744',
          })
        }

        annotations.push({
          entryTime: snapToCandle(
            toChartTime(trade.opened_at),
            candleInfos,
            trade.entry_price,
          ),
          entryPrice: trade.entry_price,
          exits: exitAnnotations,
          color,
          label: `${idPrefix} ${source} ${dir}${typeTag}`,
          isLong,
          isOpen: trade._type === 'open',
        })
      }

      tradesRef.current = annotations

      // Collect zone TVIDs referenced by trades
      const sourceZids = new Set<string>()
      const targetZids = new Set<string>()

      for (const trade of allTrades) {
        if (
          trade.trade_alert?.source === 'FVGREV'
          && trade.trade_alert.zone_tvid
        ) {
          sourceZids.add(trade.trade_alert.zone_tvid)
        }
        if (trade.targets) {
          for (const target of trade.targets) {
            if (target.level.tvid && target.level.name.startsWith('fvg_')) {
              targetZids.add(target.level.tvid)
            }
          }
        }
        for (const exit of trade.exits ?? trade.partial_exits ?? []) {
          if (exit.level_tvid) targetZids.add(exit.level_tvid)
        }
      }

      const allTvids = [...new Set([...sourceZids, ...targetZids])]
      const zones = allTvids.length > 0 ? await api.getZonesByTvids(allTvids) : []

      zonesRef.current = zones.map((z) => {
        const tvid = z.tvid ?? ''
        return {
          top: z.top,
          bottom: z.bottom,
          type: z.zone_type as 'demand' | 'supply',
          role: sourceZids.has(tvid)
            ? ('source' as const)
            : ('target' as const),
          tvid,
        }
      })

      if (annotations.length > 0) {
        console.log(
          `[PriceActionChart] ${annotations.length} trades, ${zonesRef.current.length} zones`,
        )
      }

      redrawRef.current?.()
    },
    [],
  )

  // Toggle KDL+VPL level lines between RTH and ON modes
  const handleLevelToggle = useCallback(
    async (mode: LevelMode) => {
      setLevelMode(mode)
      const series = seriesRef.current
      if (!series) return

      // Remove existing toggle lines
      for (const line of kdlLinesRef.current) {
        series.removePriceLine(line)
      }
      kdlLinesRef.current = []

      // Fetch KDL+VPL with appropriate cutoff (fast path — source filter skips MA computation)
      const opts = mode === 'rth'
        ? { source: TOGGLE_SOURCE_PARAM, before: rthLevelCutoff(date) }
        : { source: TOGGLE_SOURCE_PARAM }
      const levels = await api.getLevels(ticker, date, opts)
      kdlLinesRef.current = drawToggleLevels(series, levels)
    },
    [ticker, date],
  )

  // Effect 1: Chart creation + candle/level data (only re-runs on ticker/date change)
  useEffect(() => {
    if (!containerRef.current) return

    let cancelled = false
    const container = containerRef.current
    candleInfosRef.current = []

    const chart = createChart(container, {
      layout: {
        background: { type: ColorType.Solid, color: '#1a1a2e' },
        textColor: '#9CA3AF',
      },
      grid: {
        vertLines: { color: '#2a2a3e' },
        horzLines: { color: '#2a2a3e' },
      },
      timeScale: {
        timeVisible: true,
        secondsVisible: false,
        borderColor: '#374151',
        tickMarkFormatter: (time: number) => {
          const d = new Date(time * 1000)
          return d.toLocaleTimeString('en-US', {
            timeZone: 'America/Los_Angeles',
            hour: '2-digit',
            minute: '2-digit',
            hour12: false,
          })
        },
      },
      rightPriceScale: {
        borderColor: '#374151',
      },
      crosshair: {
        mode: 0,
      },
      localization: {
        timeFormatter: (time: number) => {
          const d = new Date(time * 1000)
          return d.toLocaleTimeString('en-US', {
            timeZone: 'America/Los_Angeles',
            hour: '2-digit',
            minute: '2-digit',
            hour12: false,
          })
        },
      },
    })

    chartRef.current = chart

    const candleSeries = chart.addSeries(CandlestickSeries, {
      upColor: '#22c55e',
      downColor: '#ef4444',
      borderDownColor: '#ef4444',
      borderUpColor: '#22c55e',
      wickDownColor: '#ef4444',
      wickUpColor: '#22c55e',
    })
    seriesRef.current = candleSeries

    // Create overlay canvas for trade annotations
    const overlay = document.createElement('canvas')
    overlay.style.position = 'absolute'
    overlay.style.top = '0'
    overlay.style.left = '0'
    overlay.style.width = '100%'
    overlay.style.height = '100%'
    overlay.style.pointerEvents = 'none'
    overlay.style.zIndex = '10'
    container.style.position = 'relative'
    container.appendChild(overlay)
    overlayRef.current = overlay

    // Redraw overlay on chart updates
    const redrawOverlay = () => {
      if (!overlay || !chartRef.current || !seriesRef.current) return
      const rect = container.getBoundingClientRect()
      const dpr = window.devicePixelRatio || 1
      overlay.width = rect.width * dpr
      overlay.height = rect.height * dpr
      overlay.style.width = `${rect.width}px`
      overlay.style.height = `${rect.height}px`
      const ctx = overlay.getContext('2d')
      if (!ctx) return
      ctx.scale(dpr, dpr)
      ctx.clearRect(0, 0, rect.width, rect.height)
      drawGap(ctx, seriesRef.current, gapRef.current)
      drawZones(ctx, chartRef.current, seriesRef.current, zonesRef.current)
      drawTradeOverlay(
        ctx,
        chartRef.current,
        seriesRef.current,
        tradesRef.current,
      )
    }
    redrawRef.current = redrawOverlay

    chart.timeScale().subscribeVisibleLogicalRangeChange(redrawOverlay)
    chart.subscribeCrosshairMove(redrawOverlay)

    // Hover detection: check if mouse is over a label, redraw with it on top
    const handleMouseMove = (e: MouseEvent) => {
      const rect = container.getBoundingClientRect()
      const mx = e.clientX - rect.left
      const my = e.clientY - rect.top
      let found = -1
      // Check in reverse so topmost (last drawn) labels are checked first
      for (let i = _labelRects.length - 1; i >= 0; i--) {
        const r = _labelRects[i]
        if (mx >= r.x && mx <= r.x + r.w && my >= r.y && my <= r.y + r.h) {
          found = i
          break
        }
      }
      if (found !== _hoveredLabel) {
        _hoveredLabel = found
        redrawOverlay()
      }
    }
    container.addEventListener('mousemove', handleMouseMove)

    const fetchData = async () => {
      setLevelMode('rth')
      setLoading(true)
      setError(null)
      setEmpty(false)

      try {
        // Parallel fetch: candles, KDL+VPL levels, and gap are independent
        const [candles, rthLevels, gap] = await Promise.all([
          api.getCandles(ticker, date),
          api.getLevels(ticker, date, {
            source: TOGGLE_SOURCE_PARAM,
            before: rthLevelCutoff(date),
          }),
          api.getGapForDate(ticker, date).catch(() => null),
        ])

        if (cancelled) return

        if (!candles || candles.length === 0) {
          setEmpty(true)
          setLoading(false)
          return
        }

        const chartCandles: CandlestickData<Time>[] = candles.map((c) => ({
          time: toChartTime(c.time) as Time,
          open: c.open,
          high: c.high,
          low: c.low,
          close: c.close,
        }))

        candleSeries.setData(chartCandles)
        kdlLinesRef.current = drawToggleLevels(candleSeries, rthLevels)

        // Store gap for overlay drawing
        if (gap) {
          const top = gap.direction === 'down'
            ? gap.fill_price
            : gap.fill_price + gap.distance
          const bottom = gap.direction === 'down'
            ? gap.fill_price - gap.distance
            : gap.fill_price
          gapRef.current = { top, bottom, filled: gap.filled_at !== null }
        } else {
          gapRef.current = null
        }

        // VWAP depends on candleTimeSet for grid snapping — fetched after candles
        const candleTimeSet = new Set(chartCandles.map((c) => c.time as number))
        try {
          const vwapData = await api.getLevelTimeSeries(ticker, date, [
            'rvw_d',
            '2dvw',
          ])
          const vwapByName = new Map<
            string,
            { time: number; value: number }[]
          >()
          for (const row of vwapData) {
            // Snap to 5-min grid and only include if a candle exists at that time
            const raw = toChartTime(row.time)
            const snapped = Math.floor(raw / 300) * 300
            if (!candleTimeSet.has(snapped)) continue
            if (!vwapByName.has(row.name)) vwapByName.set(row.name, [])
            const arr = vwapByName.get(row.name)!
            // Deduplicate: if we already have a point at this snapped time, skip
            if (arr.length > 0 && arr[arr.length - 1].time === snapped) continue
            arr.push({ time: snapped, value: row.price })
          }

          // Daily VWAP — black
          const dailyVwap = vwapByName.get('rvw_d')
          if (dailyVwap && dailyVwap.length > 0) {
            const dailySeries = chart.addSeries(LineSeries, {
              color: '#ffffff',
              lineWidth: 2,
              title: '1D VWAP',
              priceLineVisible: false,
              lastValueVisible: true,
            })
            dailySeries.setData(
              dailyVwap.map((d) => ({ time: d.time as Time, value: d.value })),
            )
          }

          // 2-Day VWAP — orange
          const twoDayVwap = vwapByName.get('2dvw')
          if (twoDayVwap && twoDayVwap.length > 0) {
            const twoDaySeries = chart.addSeries(LineSeries, {
              color: '#ff9800',
              lineWidth: 2,
              title: '2D VWAP',
              priceLineVisible: false,
              lastValueVisible: true,
            })
            twoDaySeries.setData(
              twoDayVwap.map((d) => ({ time: d.time as Time, value: d.value })),
            )
          }
        } catch {
          // VWAP data may not be available — non-critical
        }

        // Store candle info for the trade annotations effect
        candleInfosRef.current = chartCandles.map((c) => ({
          time: c.time as number,
          high: c.high,
          low: c.low,
        }))

        // Build trade annotations now that candle data is available
        await updateTradeAnnotations({
          closed: closedTradesRef.current,
          open: openTradesRef.current,
          carryover: carriedOverTradesRef.current,
        })

        chart.timeScale().fitContent()
        setTimeout(redrawOverlay, 100)
        setTimeout(redrawOverlay, 300)

        setLoading(false)
      } catch (err) {
        if (cancelled) return
        console.error('Failed to load price action chart:', err)
        setError('Failed to load chart data')
        setLoading(false)
      }
    }

    fetchData()

    // Handle resize
    const resizeObserver = new ResizeObserver(() => {
      const rect = container.getBoundingClientRect()
      chart.applyOptions({ width: rect.width, height: rect.height })
      redrawOverlay()
    })
    resizeObserver.observe(container)

    return () => {
      cancelled = true
      redrawRef.current = null
      resizeObserver.disconnect()
      container.removeEventListener('mousemove', handleMouseMove)
      chart.timeScale().unsubscribeVisibleLogicalRangeChange(redrawOverlay)
      chart.remove()
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay)
      chartRef.current = null
      seriesRef.current = null
      overlayRef.current = null
    }
  }, [ticker, date, updateTradeAnnotations])

  // Effect 2: Update trade annotations when trades change (no loading state, just overlay redraw)
  useEffect(() => {
    closedTradesRef.current = closedTrades
    openTradesRef.current = openTrades
    carriedOverTradesRef.current = carriedOverTrades
    updateTradeAnnotations({
      closed: closedTrades,
      open: openTrades,
      carryover: carriedOverTrades,
    })
  }, [closedTrades, openTrades, carriedOverTrades, updateTradeAnnotations])

  return (
    <div className='relative w-full' style={{ height: 750 }}>
      {loading && (
        <div className='absolute inset-0 flex items-center justify-center bg-[#1a1a2e] z-20'>
          <p className='text-muted-foreground'>Loading chart...</p>
        </div>
      )}
      {error && (
        <div className='absolute inset-0 flex items-center justify-center bg-[#1a1a2e] z-20'>
          <p className='text-destructive'>{error}</p>
        </div>
      )}
      {empty && !loading && (
        <div className='absolute inset-0 flex items-center justify-center bg-[#1a1a2e] z-20'>
          <p className='text-muted-foreground'>
            No candle data available for {date}
          </p>
        </div>
      )}
      <div ref={containerRef} className='w-full h-full' />
      {/* Level mode toggle */}
      <div className='absolute top-2 left-2 z-30 flex rounded-md overflow-hidden border border-zinc-600'>
        <button
          onClick={() => handleLevelToggle('rth')}
          className={`px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
            levelMode === 'rth'
              ? 'bg-zinc-600 text-white'
              : 'bg-zinc-800 text-zinc-400 hover:text-zinc-200'
          }`}
        >
          RTH Levels
        </button>
        <button
          onClick={() => handleLevelToggle('on')}
          className={`px-2.5 py-1 text-xs font-medium transition-colors cursor-pointer ${
            levelMode === 'on'
              ? 'bg-zinc-600 text-white'
              : 'bg-zinc-800 text-zinc-400 hover:text-zinc-200'
          }`}
        >
          ON Levels
        </button>
      </div>
      {/* Day navigation arrows */}
      {onPrevDay && (
        <button
          onClick={onPrevDay}
          className='absolute left-0 top-0 bottom-0 w-[50px] z-30 flex items-center justify-center
            opacity-0 hover:opacity-100 transition-opacity duration-200 cursor-pointer'
          style={{
            background: 'linear-gradient(to right, rgba(255,255,255,0.08), transparent)',
          }}
          title='Previous day'
        >
          <svg width='24' height='48' viewBox='0 0 24 48' fill='none'>
            <path
              d='M20 4L4 24L20 44'
              stroke='rgba(255,255,255,0.5)'
              strokeWidth='3'
              strokeLinecap='round'
              strokeLinejoin='round'
            />
          </svg>
        </button>
      )}
      {onNextDay && (
        <button
          onClick={onNextDay}
          className='absolute right-[80px] top-0 bottom-0 w-[50px] z-30 flex items-center justify-center
            opacity-0 hover:opacity-100 transition-opacity duration-200 cursor-pointer'
          style={{
            background: 'linear-gradient(to left, rgba(255,255,255,0.08), transparent)',
          }}
          title='Next day'
        >
          <svg width='24' height='48' viewBox='0 0 24 48' fill='none'>
            <path
              d='M4 4L20 24L4 44'
              stroke='rgba(255,255,255,0.5)'
              strokeWidth='3'
              strokeLinecap='round'
              strokeLinejoin='round'
            />
          </svg>
        </button>
      )}
    </div>
  )
})
