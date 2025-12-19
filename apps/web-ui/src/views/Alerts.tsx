import { useEffect } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Select } from '@/components/ui/select'
import { AlertCard } from '@/components/alerts/AlertCard'
import { useAlertsStore } from '@/stores/useAlertsStore'

export function Alerts() {
  const { alerts, loading, filter, fetchAlerts, setFilter } = useAlertsStore()

  useEffect(() => {
    fetchAlerts()
  }, [fetchAlerts])

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Alert Stream</h2>
        <div className="flex gap-2">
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
          <Button onClick={fetchAlerts}>Refresh</Button>
        </div>
      </div>

      {loading && alerts.length === 0 ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">Loading alerts...</p>
          </CardContent>
        </Card>
      ) : alerts.length === 0 ? (
        <Card>
          <CardContent className="flex items-center justify-center h-32">
            <p className="text-muted-foreground">No alerts found</p>
          </CardContent>
        </Card>
      ) : (
        <div className="space-y-2">
          {alerts.map((alert) => (
            <AlertCard key={alert.id} alert={alert} />
          ))}
        </div>
      )}
    </div>
  )
}
