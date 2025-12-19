import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Badge } from '@/components/ui/badge'
import { useSystemStore } from '@/stores/useSystemStore'
import { usePositionsStore } from '@/stores/usePositionsStore'
import { useAlertsStore } from '@/stores/useAlertsStore'
import { Dashboard } from './Dashboard'
import { Alerts } from './Alerts'
import { Levels } from './Levels'
import { Report } from './Report'

export function MainView() {
  const { activeTab, setActiveTab } = useSystemStore()
  const { summary } = usePositionsStore()
  const { alerts } = useAlertsStore()

  return (
    <div>
      <Tabs className="mb-6">
        <TabsList>
          <TabsTrigger
            active={activeTab === 'dashboard'}
            onClick={() => setActiveTab('dashboard')}
          >
            Dashboard
            {summary && summary.open_count > 0 && (
              <Badge variant="default" className="ml-2">
                {summary.open_count}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'alerts'}
            onClick={() => setActiveTab('alerts')}
          >
            Alerts
            {alerts.length > 0 && (
              <Badge variant="secondary" className="ml-2">
                {alerts.length}
              </Badge>
            )}
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'levels'}
            onClick={() => setActiveTab('levels')}
          >
            Levels
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'reports'}
            onClick={() => setActiveTab('reports')}
          >
            Reports
          </TabsTrigger>
        </TabsList>
      </Tabs>

      {activeTab === 'dashboard' && <Dashboard />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'levels' && <Levels />}
      {activeTab === 'reports' && <Report />}
    </div>
  )
}
