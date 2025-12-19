import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { AlertCard } from '@/components/alerts/AlertCard'
import { useAlertsStore } from '@/stores/useAlertsStore'

export function Alerts() {
  const { alerts, loading, filter, fetchAlerts, setFilter } = useAlertsStore()
  const [searchText, setSearchText] = useState('')

  useEffect(() => {
    fetchAlerts()
  }, [fetchAlerts])

  const filteredAlerts = alerts.filter((alert) => {
    if (!searchText) return true
    const searchLower = searchText.toLowerCase()
    return (
      alert.message?.toLowerCase().includes(searchLower) ||
      alert.ticker?.toLowerCase().includes(searchLower) ||
      alert.source?.toLowerCase().includes(searchLower)
    )
  })

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Alert Stream</h2>
        <div className="flex gap-2">
          <input
            type="text"
            placeholder="Filter by text (e.g., MES)..."
            value={searchText}
            onChange={(e) => setSearchText(e.target.value)}
            className="px-3 py-2 bg-card border border-border rounded-md text-sm w-64"
          />
          <Select
            value={filter || 'all'}
            onChange={(e) => setFilter(e.target.value === 'all' ? null : e.target.value)}
            className="w-40"
          >
            <option value="all">All Alerts</option>
            <option value="signal">Signals Only</option>
            <option value="level">Levels</option>
            <option value="zone">Zones</option>
            <option value="price">Price Updates</option>
          </Select>
        </div>
      </div>

      {loading && alerts.length === 0 ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">Loading alerts...</p>
          </CardContent>
        </Card>
      ) : filteredAlerts.length === 0 ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">
              {searchText ? `No alerts matching "${searchText}"` : 'No alerts found'}
            </p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-2">
          {filteredAlerts.map((alert) => (
            <AlertCard key={alert.id} alert={alert} />
          ))}
        </div>
      )}
    </div>
  )
}
