import { useState } from 'react'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { Dashboard } from './Dashboard'
import { Alerts } from './Alerts'
import { Report } from './Report'

export function MainView() {
  const [activeTab, setActiveTab] = useState<'dashboard' | 'alerts' | 'report'>('dashboard')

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
            active={activeTab === 'report'}
            onClick={() => setActiveTab('report')}
          >
            Report
          </TabsTrigger>
        </TabsList>
      </Tabs>

      {activeTab === 'dashboard' && <Dashboard />}
      {activeTab === 'alerts' && <Alerts />}
      {activeTab === 'report' && <Report />}
    </div>
  )
}
