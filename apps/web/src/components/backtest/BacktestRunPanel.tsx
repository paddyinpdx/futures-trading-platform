// dprint-ignore-file
import React, { useMemo, useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { AlertTriangle, ArrowRight, ArrowUpDown, Database, Download } from 'lucide-react'
import { StatsGrid } from '@/components/trading/StatsGrid'
import { StatusDot } from '@/components/common/ConnectionStatus'
import { LEVEL_DISPLAY_NAMES } from '@/lib/utils'
import { getTradingDate } from '@/utils/tradingDate'
import type { BacktestResult, ContextDataDay } from '@/types/backtest'

type DaySortField = 'date' | 'trades' | 'disqual' | 'maxOpen' | 'wins' | 'winRate' | 'points' | 'pnl' | 'drawdown'

interface BacktestRunPanelProps {
  result: BacktestResult
  selectedDay: string
  onDaySelect: (day: string) => void
  onNavigateToDay: (date: string) => void
  onExport: (runId: string) => void
  anomalyCount?: number
}

export function BacktestRunPanel({ result, selectedDay, onDaySelect, onNavigateToDay, onExport, anomalyCount = 0 }: BacktestRunPanelProps) {
  // Sort state for daily results table
  const [daySortField, setDaySortField] = useState<DaySortField>('pnl')
  const [daySortAsc, setDaySortAsc] = useState(true)

  // Prefer the server-computed total (works for any loaded run); fall back to
  // the export-derived prop for paths that don't carry it.
  const anomalyTotal = result.anomaly_total ?? anomalyCount

  // Computed stats based on day selection
  const displayedStats = useMemo(() => {
    if (!result) return null

    if (selectedDay === 'all' || !result.daily_results) {
      return {
        trades: result.total_trades,
        openCount: result.open_count || 0,
        wins: result.wins,
        losses: result.losses,
        winRate: result.win_rate,
        profitFactor: result.profit_factor ?? null,
        points: result.total_points,
        pnl: result.total_pnl_dollars,
        maxDrawdown: result.max_drawdown ?? null,
        maxDrawdownPoints: result.max_drawdown_points ?? null,
        circuitBreaker: result.circuit_breaker_count
          ? { triggered: true, dayCount: result.circuit_breaker_count }
          : null,
      }
    }

    const dayResult = result.daily_results.find(d => d.date === selectedDay)
    if (!dayResult) return null

    return {
      trades: dayResult.trades,
      openCount: dayResult.open_count || 0,
      wins: dayResult.wins,
      losses: dayResult.losses,
      winRate: dayResult.win_rate ?? 0,
      points: dayResult.points || 0,
      pnl: dayResult.pnl_dollars,
      maxDrawdown: dayResult.max_drawdown ?? null,
      maxDrawdownPoints: dayResult.max_drawdown_points ?? null,
      circuitBreaker: dayResult.circuit_breaker?.triggered
        ? {
            triggered: true,
            triggeredAt: dayResult.circuit_breaker.triggered_at,
            tradesClosed: dayResult.circuit_breaker.trades_closed,
            pnlAtTrigger: dayResult.circuit_breaker.daily_pnl_at_trigger,
          }
        : null,
    }
  }, [result, selectedDay])

  if (!displayedStats) return null

  return (
    <div className="space-y-4">
      {/* Price Coverage Report */}
      {result.price_coverage && result.price_coverage.length > 0 && (() => {
        const totalExpected = result.price_coverage!.reduce((s, d) => s + d.expected_points, 0)
        const totalCovered = result.price_coverage!.reduce((s, d) => s + d.covered_points, 0)
        const overallPct = totalExpected > 0 ? (100 * totalCovered / totalExpected).toFixed(1) : '100.0'
        const totalSigGaps = result.price_coverage!.reduce((s, d) => s + d.significant_gaps.length, 0)
        const isHighCoverage = parseFloat(overallPct) >= 95

        if (isHighCoverage) return (
          <details className="p-4 rounded-lg border border-green-500/30 bg-green-500/5">
            <summary className="cursor-pointer text-sm font-medium text-green-500">
              Price coverage for days which had trades open: {overallPct}% ({totalCovered.toLocaleString()}/{totalExpected.toLocaleString()} points)
            </summary>
            <div className="mt-3 space-y-3 text-xs">
              {result.price_coverage!.map((day, di) => (
                <div key={di}>
                  <div className="font-medium text-muted-foreground mb-1">
                    {day.date} — {day.coverage_pct}% ({day.check_range})
                  </div>
                  {day.significant_gaps.length > 0 && (
                    <div className="ml-3 space-y-0.5 text-muted-foreground">
                      {day.significant_gaps.map((g, gi) => (
                        <div key={gi}>
                          {g.start} – {g.end} ({g.duration})
                          {g.trades_open && g.trades_open.length > 0 && (
                            <span className="text-red-400 ml-2">
                              — {g.trades_open.join(', ')} open
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                  {day.minor_gap_count > 0 && (
                    <div className="ml-3 text-muted-foreground/60">
                      + {day.minor_gap_count} minor gap{day.minor_gap_count !== 1 ? 's' : ''} ≤ 30s ({day.minor_missing_points} points)
                    </div>
                  )}
                </div>
              ))}
            </div>
          </details>
        )

        return (
          <details className="p-4 rounded-lg border border-yellow-500/30 bg-yellow-500/5">
            <summary className="cursor-pointer text-sm font-medium text-yellow-500 flex items-center gap-2">
              <AlertTriangle className="h-4 w-4" />
              Price coverage for days which had trades open: {overallPct}% ({totalCovered.toLocaleString()}/{totalExpected.toLocaleString()} points){totalSigGaps > 0 && ` — ${totalSigGaps} gap${totalSigGaps !== 1 ? 's' : ''} > 30s`}
            </summary>
            <div className="mt-3 space-y-3 text-xs">
              {result.price_coverage!.map((day, di) => (
                <div key={di}>
                  <div className="font-medium text-muted-foreground mb-1">
                    {day.date} — {day.coverage_pct}% ({day.check_range})
                  </div>
                  {day.significant_gaps.length > 0 && (
                    <div className="ml-3 space-y-0.5 text-muted-foreground">
                      {day.significant_gaps.map((g, gi) => (
                        <div key={gi}>
                          {g.start} – {g.end} ({g.duration})
                          {g.trades_open && g.trades_open.length > 0 && (
                            <span className="text-red-400 ml-2">
                              — {g.trades_open.join(', ')} open
                            </span>
                          )}
                        </div>
                      ))}
                    </div>
                  )}
                  {day.minor_gap_count > 0 && (
                    <div className="ml-3 text-muted-foreground/60">
                      + {day.minor_gap_count} minor gap{day.minor_gap_count !== 1 ? 's' : ''} ≤ 30s ({day.minor_missing_points} points)
                    </div>
                  )}
                </div>
              ))}
            </div>
          </details>
        )
      })()}

      {/* Context Data Quality */}
      {result.context_data && result.context_data.length > 0 && (() => {
        const allOk = result.context_data!.every(d => d.overall_status === 'ok')
        const issueCount = result.context_data!.filter(d => d.overall_status !== 'ok').length
        const borderColor = allOk ? 'border-green-500/30 bg-green-500/5' : 'border-yellow-500/30 bg-yellow-500/5'
        const textColor = allOk ? 'text-green-500' : 'text-yellow-500'
        const isSingleDay = result.context_data!.length === 1

        return (
          <details className={`p-4 rounded-lg border ${borderColor}`}>
            <summary className={`cursor-pointer text-sm font-medium ${textColor}`}>
              {!allOk && <AlertTriangle className="h-4 w-4 inline-block align-text-bottom mr-1.5" />}
              {allOk ? 'Context data: all ok' : `Context data: ${issueCount} day${issueCount !== 1 ? 's' : ''} with issues`}
            </summary>
            <div className="mt-3 space-y-4 text-xs">
              {result.context_data!.map((day, di) => (
                <div key={di}>
                  {!isSingleDay && (
                    <div className="font-bold text-muted-foreground mb-2">{day.date}</div>
                  )}
                  <div className="mb-0.5">
                    <div className="text-[10px] font-medium uppercase tracking-wider text-muted-foreground mb-0.5">Levels</div>
                    <div className="grid grid-cols-3 gap-x-4 gap-y-0.5">
                      {Object.entries(day.levels).flatMap(([source, check]) => {
                        const items: { name: string; displayName: string; source: string; present: boolean }[] = []
                        for (const name of check.expected ?? []) {
                          items.push({
                            name,
                            displayName: LEVEL_DISPLAY_NAMES[name] ?? name,
                            source,
                            present: !(check.missing?.includes(name)),
                          })
                        }
                        for (const name of check.auto_calculated ?? []) {
                          items.push({
                            name,
                            displayName: LEVEL_DISPLAY_NAMES[name] ?? name,
                            source: 'auto-calculated',
                            present: true,
                          })
                        }
                        return items
                      }).map(item => (
                        <div key={item.name} className="flex items-center justify-between gap-2 text-xs">
                          <div className="flex items-center gap-1.5 min-w-0">
                            <StatusDot status={item.present ? 'ok' : 'error'} />
                            <span className={`truncate ${item.present ? 'text-muted-foreground' : 'text-destructive'}`}>{item.displayName}</span>
                          </div>
                          <span className="text-muted-foreground/50 text-[10px] shrink-0">{item.source}</span>
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="grid grid-cols-3 gap-x-4 text-xs">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <StatusDot status={day.zones.status} />
                        <span className="text-muted-foreground">Zones</span>
                      </div>
                      <span className="text-muted-foreground/50 text-[10px]">{day.zones.count ?? 0} nearby / {day.zones.total ?? 0} total</span>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </details>
        )
      })()}

      {/* Anomaly warning — shown for any loaded run with anomalies, not just fresh exports */}
      {(() => {
        const total = anomalyTotal
        if (!total || total <= 0) return null
        const breakdown = result.anomaly_counts
          ? Object.entries(result.anomaly_counts).map(([k, v]) => `${k}: ${v}`).join(', ')
          : null
        return (
          <div className="rounded-md border border-red-500/40 bg-red-500/10 px-3 py-2 flex items-start gap-2">
            <AlertTriangle className="w-4 h-4 text-red-400 mt-0.5 shrink-0" />
            <div className="text-xs">
              <span className="text-red-400 font-semibold">{total} {total === 1 ? 'anomaly' : 'anomalies'} detected</span>
              <span className="text-muted-foreground"> — review before trusting these results.</span>
              {breakdown && <span className="text-muted-foreground/80"> ({breakdown})</span>}
            </div>
          </div>
        )
      })()}

      {/* Stats Grid */}
      <StatsGrid
        totalTrades={displayedStats.trades + displayedStats.openCount}
        wins={displayedStats.wins}
        losses={displayedStats.losses}
        totalPoints={displayedStats.points}
        totalPnl={displayedStats.pnl}
        winRate={displayedStats.winRate}
        profitFactor={displayedStats.profitFactor}
        maxDrawdown={displayedStats.maxDrawdown}
        maxDrawdownPoints={displayedStats.maxDrawdownPoints}
        openCount={displayedStats.openCount}
        circuitBreaker={displayedStats.circuitBreaker}
        days={selectedDay === 'all' ? result.daily_results?.length : undefined}
      />

      {/* Download Excel */}
      {result.run_id && (
        <div className="flex justify-center">
          <Button
            className="bg-blue-600 hover:bg-blue-700 text-white cursor-pointer"
            size="lg"
            onClick={() => onExport(result.run_id!)}
          >
            <Download className="w-4 h-4 mr-2" /> Download Full Analysis (Excel)
            {anomalyTotal > 0 && (
              <span className="ml-2 inline-flex items-center">
                <AlertTriangle className="w-4 h-4 text-red-400" />
                <span className="text-red-400 text-xs ml-1">{anomalyTotal} anomalies</span>
              </span>
            )}
          </Button>
        </div>
      )}

      {/* Daily Results Table */}
      {result.date_range && result.daily_results && result.daily_results.length > 0 ? (() => {
        const toggleSort = (field: DaySortField) => {
          if (daySortField === field) {
            setDaySortAsc(!daySortAsc)
          } else {
            setDaySortField(field)
            setDaySortAsc(field === 'date')
          }
        }

        const SortHeader = ({ field, children }: { field: DaySortField; children: React.ReactNode }) => (
          <th
            className="p-2 text-left cursor-pointer hover:text-foreground select-none"
            onClick={() => toggleSort(field)}
          >
            <span className="inline-flex items-center gap-1">
              {children}
              {daySortField === field && (
                <ArrowUpDown className="w-3 h-3 text-blue-400" />
              )}
            </span>
          </th>
        )

        const sortedDays = [...result.daily_results].sort((a, b) => {
          let cmp = 0
          switch (daySortField) {
            case 'date': cmp = a.date.localeCompare(b.date); break
            case 'trades': cmp = a.trades - b.trades; break
            case 'disqual': cmp = (a.disqual_count ?? 0) - (b.disqual_count ?? 0); break
            case 'maxOpen': cmp = (a.max_open ?? 0) - (b.max_open ?? 0); break
            case 'wins': cmp = a.wins - b.wins; break
            case 'winRate': cmp = (a.win_rate ?? 0) - (b.win_rate ?? 0); break
            case 'points': cmp = (a.points || 0) - (b.points || 0); break
            case 'pnl': cmp = a.pnl_dollars - b.pnl_dollars; break
            case 'drawdown': cmp = (a.max_drawdown ?? 0) - (b.max_drawdown ?? 0); break
          }
          return daySortAsc ? cmp : -cmp
        })

        const hasDrawdown = result.daily_results.some(d => d.max_drawdown != null && d.max_drawdown < 0)

        const coverageByDate: Record<string, number> = {}
        if (result.price_coverage) {
          for (const cov of result.price_coverage) {
            coverageByDate[cov.date] = cov.coverage_pct
          }
        }

        const contextByDate: Record<string, ContextDataDay> = {}
        if (result.context_data) {
          for (const cd of result.context_data) {
            contextByDate[cd.date] = cd
          }
        }

        return (
          <Card>
            <CardHeader className="pb-2">
              <div className="flex items-center justify-between">
                <CardTitle className="text-sm font-medium">Daily Results ({result.daily_results.length} days)</CardTitle>
                <Button
                  variant={selectedDay === 'all' ? 'default' : 'outline'}
                  size="sm"
                  className="h-7 text-xs"
                  onClick={() => onDaySelect('all')}
                >
                  All Days
                </Button>
              </div>
            </CardHeader>
            <CardContent className="pt-0">
              <div className="rounded border overflow-auto">
                <table className="w-full text-sm">
                  <thead className="bg-muted/50 text-muted-foreground text-xs">
                    <tr>
                      <SortHeader field="date">Date</SortHeader>
                      <SortHeader field="trades">Trades</SortHeader>
                      <SortHeader field="disqual">Disqual</SortHeader>
                      <SortHeader field="maxOpen">Max Open</SortHeader>
                      <SortHeader field="wins">W/L/BE</SortHeader>
                      <SortHeader field="winRate">Win %</SortHeader>
                      <SortHeader field="points">Points</SortHeader>
                      <SortHeader field="pnl">P&L</SortHeader>
                      {hasDrawdown && <SortHeader field="drawdown">Max Drawdown</SortHeader>}
                      <th className="p-2 w-10"></th>
                    </tr>
                  </thead>
                  <tbody>
                    {sortedDays.map((day) => {
                      const pnl = day.pnl_dollars
                      const be = day.trades - day.wins - day.losses
                      const isSelected = selectedDay === day.date
                      const hasCB = day.circuit_breaker?.triggered

                      return (
                        <tr
                          key={day.date}
                          className={`border-t cursor-pointer hover:bg-muted/30 transition-colors ${isSelected ? 'bg-blue-500/10' : ''}`}
                          onClick={() => onDaySelect(isSelected ? 'all' : day.date)}
                        >
                          <td className="p-2 font-medium">
                            <span className="inline-flex items-center gap-1">
                              {day.date}
                              {coverageByDate[day.date] !== undefined && coverageByDate[day.date] < 97 && (
                                <span title={`Price coverage: ${coverageByDate[day.date].toFixed(1)}% — data gaps may affect results`}>
                                  <AlertTriangle className="w-3.5 h-3.5 text-yellow-500" />
                                </span>
                              )}
                              {contextByDate[day.date] && contextByDate[day.date].overall_status !== 'ok' && (
                                <span title={`Context data: ${contextByDate[day.date].overall_status} — some qualification data may be missing`}>
                                  <Database
                                    className={`w-3.5 h-3.5 ${contextByDate[day.date].overall_status === 'error' ? 'text-red-500' : 'text-yellow-500'}`}
                                  />
                                </span>
                              )}
                              {hasCB && (
                                <span
                                  className="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-red-500/20 text-red-400"
                                  title={`Circuit breaker fired at ${new Date(day.circuit_breaker!.triggered_at).toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' })} — closed ${day.circuit_breaker!.trades_closed} trades, P&L: $${day.circuit_breaker!.daily_pnl_at_trigger}`}
                                >
                                  CB
                                </span>
                              )}
                            </span>
                          </td>
                          <td className="p-2">{day.trades}</td>
                          <td className="p-2 text-muted-foreground">{day.disqual_count ?? 0}</td>
                          <td className="p-2">{day.max_open ?? '—'}</td>
                          <td className="p-2">
                            <span className="text-green-500">{day.wins}</span>
                            {' / '}
                            <span className="text-red-500">{day.losses}</span>
                            {' / '}
                            <span className="text-blue-500">{be}</span>
                          </td>
                          <td className={`p-2 ${(day.win_rate ?? 0) >= 70 ? 'text-green-500' : (day.win_rate ?? 0) >= 50 ? 'text-yellow-500' : 'text-red-500'}`}>
                            {(day.win_rate ?? 0).toFixed(0)}%
                          </td>
                          <td className={`p-2 font-medium ${(day.points || 0) >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                            {(day.points || 0) >= 0 ? '+' : ''}{(day.points || 0).toFixed(1)}
                          </td>
                          <td className={`p-2 font-bold ${pnl >= 0 ? 'text-green-500' : 'text-red-500'}`}>
                            {pnl >= 0 ? '+' : ''}${pnl.toFixed(0)}
                          </td>
                          {hasDrawdown && (
                            <td className="p-2 text-red-500">
                              {day.max_drawdown != null && day.max_drawdown < 0
                                ? `${day.max_drawdown_points != null ? day.max_drawdown_points.toFixed(1) : '?'} / $${day.max_drawdown.toFixed(0)}`
                                : '—'}
                            </td>
                          )}
                          <td className="p-2">
                            <Button
                              variant="ghost"
                              size="sm"
                              className="h-6 w-6 p-0"
                              onClick={(e) => {
                                e.stopPropagation()
                                onNavigateToDay(day.date)
                              }}
                              title="Go to Dashboard"
                            >
                              <ArrowRight className="w-3.5 h-3.5" />
                            </Button>
                          </td>
                        </tr>
                      )
                    })}
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
        )
      })() : (
        <Button
          onClick={() => onNavigateToDay(result.date_range?.start || result.daily_results?.[0]?.date || getTradingDate())}
          className="w-full bg-green-600 hover:bg-green-700"
          size="lg"
        >
          <ArrowRight className="w-5 h-5 mr-2" />
          Go to Dashboard
        </Button>
      )}
    </div>
  )
}
