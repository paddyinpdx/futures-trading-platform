import type { ReactNode } from 'react'
import { Header } from './Header'
import { SchwabAuthBanner } from '@/components/common/SchwabAuthBanner'

interface AppShellProps {
  children: ReactNode
}

export function AppShell({ children }: AppShellProps) {
  return (
    <div className="min-h-screen bg-background">
      <SchwabAuthBanner />
      <Header />
      <main className="container mx-auto p-6">
        {children}
      </main>
    </div>
  )
}
