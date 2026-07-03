import { ConfluencesTab } from '@/components/native/ConfluencesTab'
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useState } from 'react'

type NativeTab = 'confluences' | 'scenarios'

export function NativeAlerts() {
  const [tab, setTab] = useState<NativeTab>('confluences')

  return (
    <div className='space-y-6'>
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>Native Alerts</h2>
      </div>

      <Tabs className='w-auto'>
        <TabsList>
          <TabsTrigger active={tab === 'confluences'} onClick={() => setTab('confluences')}>
            Confluences
          </TabsTrigger>
          <TabsTrigger active={tab === 'scenarios'} onClick={() => setTab('scenarios')}>
            Scenarios
          </TabsTrigger>
        </TabsList>
      </Tabs>

      {tab === 'confluences' && <ConfluencesTab />}
      {tab === 'scenarios' && (
        <div className='flex items-center justify-center py-24 text-muted-foreground'>
          Scenarios — coming soon.
        </div>
      )}
    </div>
  )
}
