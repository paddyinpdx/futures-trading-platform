import { useEffect, useState } from 'react'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { PnLDisplay } from '@/components/trading/PnLDisplay'
import { api } from '@/api/client'
import type { DailyReport } from '@/api/types'

export function Report() {
  const [report, setReport] = useState<DailyReport | null>(null)
  const [loading, setLoading] = useState(true)
  const [availableReports, setAvailableReports] = useState<Array<{ report_date: string; total_trades: number; win_rate: number; total_pnl_dollars: number }>>([])
  const [selectedDate, setSelectedDate] = useState<string>('')

  const fetchReport = async (date?: string) => {
    setLoading(true)
    try {
      const data = await api.getReport(date)
      setReport(data)
    } catch (error) {
      console.error('Failed to fetch report:', error)
    } finally {
      setLoading(false)
    }
  }

  const fetchAvailableReports = async () => {
    try {
      const reports = await api.getReports()
      setAvailableReports(reports)
    } catch (error) {
      console.error('Failed to fetch available reports:', error)
    }
  }

  useEffect(() => {
    const loadReports = async () => {
      await fetchAvailableReports()
      await fetchReport()
    }
    loadReports()
  }, [])

  const handleDateChange = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const date = e.target.value
    setSelectedDate(date)
    fetchReport(date)
  }

  if (loading) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center h-64">
          <p className="text-muted-foreground">Loading report...</p>
        </CardContent>
      </Card>
    )
  }

  if (!report) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center h-64">
          <p className="text-muted-foreground">No report available for today</p>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Daily Reports</h2>
        <div className="flex gap-2 items-center">
          {availableReports.length > 0 && (
            <Select value={selectedDate || availableReports[0]?.report_date} onChange={handleDateChange} className="w-48">
              {availableReports.map((r) => (
                <option key={r.report_date} value={r.report_date}>
                  {new Date(r.report_date).toLocaleDateString()} ({r.total_trades} trades)
                </option>
              ))}
            </Select>
          )}
          <Button variant="outline" onClick={() => api.triggerEOD()}>
            Trigger EOD
          </Button>
        </div>
      </div>

      {/* Stats Grid */}
      <div className="grid gap-4 md:grid-cols-4">
        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Total Trades</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{report.total_trades}</div>
            <p className="text-xs text-muted-foreground">
              {report.wins}W / {report.losses}L / {report.breakevens}BE
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Win Rate</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{(report.win_rate ?? 0).toFixed(1)}%</div>
            <p className="text-xs text-muted-foreground">
              {report.wins} winners
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Total P&L</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">
              <PnLDisplay value={report.total_pnl_dollars} type="currency" />
            </div>
            <p className="text-xs text-muted-foreground">
              <PnLDisplay value={report.total_pnl_pct} type="percent" />
            </p>
          </CardContent>
        </Card>

        <Card>
          <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-2">
            <CardTitle className="text-sm font-medium">Profit Factor</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="text-2xl font-bold">{(report.profit_factor ?? 0).toFixed(2)}</div>
            <p className="text-xs text-muted-foreground">
              Wins / Losses
            </p>
          </CardContent>
        </Card>
      </div>

      {/* Win/Loss Stats */}
      <div className="grid gap-4 md:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle className="text-sm font-medium">Average Winner</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="space-y-2">
              <div className="flex justify-between">
                <span className="text-sm text-muted-foreground">Avg Win %</span>
                <span className="text-sm font-semibold text-success">
                  +{(report.avg_win_pct ?? 0).toFixed(1)}%
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-sm text-muted-foreground">Largest Win %</span>
                <span className="text-sm font-semibold text-success">
                  +{(report.largest_win_pct ?? 0).toFixed(1)}%
                </span>
              </div>
            </div>
          </CardContent>
        </Card>

        <Card>
          <CardHeader>
            <CardTitle className="text-sm font-medium">Average Loser</CardTitle>
          </CardHeader>
          <CardContent>
            <div className="space-y-2">
              <div className="flex justify-between">
                <span className="text-sm text-muted-foreground">Avg Loss %</span>
                <span className="text-sm font-semibold text-destructive">
                  {(report.avg_loss_pct ?? 0).toFixed(1)}%
                </span>
              </div>
              <div className="flex justify-between">
                <span className="text-sm text-muted-foreground">Largest Loss %</span>
                <span className="text-sm font-semibold text-destructive">
                  {(report.largest_loss_pct ?? 0).toFixed(1)}%
                </span>
              </div>
            </div>
          </CardContent>
        </Card>
      </div>
    </div>
  )
}
