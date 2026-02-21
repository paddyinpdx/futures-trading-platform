import { FomcWarningBanner } from '@/components/common/FomcWarningBanner'
import type { ReactNode } from 'react'
import { Header } from './Header'

interface AppShellProps {
  children: ReactNode
}

export function AppShell({ children }: AppShellProps) {
  return (
    <div className='min-h-screen bg-background'>
      <FomcWarningBanner />
      <Header />
      <main className='px-6 py-6'>
        {children}
      </main>
    </div>
  )
}
