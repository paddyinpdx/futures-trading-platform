import { useSystemStore } from '@/stores/useSystemStore'
import { cn } from '@/lib/utils'

export function ConnectionStatus() {
  const { connected } = useSystemStore()

  return (
    <div className="flex items-center gap-2">
      <div
        className={cn(
          'h-2 w-2 rounded-full',
          connected ? 'bg-success animate-pulse' : 'bg-destructive'
        )}
      />
      <span className="text-xs text-muted-foreground">
        {connected ? 'Server Online' : 'Disconnected'}
      </span>
    </div>
  )
}
