import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useSystemStore } from '@/stores/useSystemStore'
import { Dashboard } from './Dashboard'
import { Alerts } from './Alerts'
import { Levels } from './Levels'
import { Report } from './Report'

export function MainView() {
  const { activeTab, setActiveTab } = useSystemStore()

  return (
    <div>
      <Tabs className="mb-6">
        <TabsList>
          <TabsTrigger
            active={activeTab === 'dashboard'}
            onClick={() => setActiveTab('dashboard')}
          >
            Dashboard
          </TabsTrigger>
          <TabsTrigger
            active={activeTab === 'alerts'}
            onClick={() => setActiveTab('alerts')}
          >
            Alerts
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
