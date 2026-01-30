import { SchwabAuthBanner } from '@/components/common/SchwabAuthBanner'
import { TunnelStatusBanner } from '@/components/common/TunnelStatusBanner'
import type { ReactNode } from 'react'
import { Header } from './Header'

interface AppShellProps {
  children: ReactNode
}

export function AppShell({ children }: AppShellProps) {
  return (
    <div className='min-h-screen bg-background'>
      <TunnelStatusBanner />
      <SchwabAuthBanner />
      <Header />
      <main className='px-6 py-6'>
        {children}
      </main>
    </div>
  )
}
