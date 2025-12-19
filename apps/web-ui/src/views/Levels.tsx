import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { api } from '@/api/client'
import type { Level } from '@/api/types'

export function Levels() {
  const [levels, setLevels] = useState<Level[]>([])
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    const fetchLevels = async () => {
      setLoading(true)
      try {
        const data = await api.getLevels()
        setLevels(data)
      } catch (error) {
        console.error('Failed to fetch levels:', error)
      } finally {
        setLoading(false)
      }
    }

    fetchLevels()
  }, [])

  if (loading) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center h-64">
          <p className="text-muted-foreground">Loading levels...</p>
        </CardContent>
      </Card>
    )
  }

  if (levels.length === 0) {
    return (
      <Card>
        <CardContent className="flex items-center justify-center h-64">
          <p className="text-muted-foreground">No levels available</p>
        </CardContent>
      </Card>
    )
  }

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">Current Levels</h2>
      </div>

      <div className="space-y-1">
        {levels.map((level) => (
          <div
            key={level.name}
            className="flex items-center gap-2 px-3 py-2 bg-card border border-border rounded-md text-sm hover:bg-accent transition-colors"
          >
            <span className="text-lg">{level.icons}</span>
            <span className="font-mono font-semibold text-primary">
              {level.price.toFixed(2)}
            </span>
            <span className="text-muted-foreground">
              {level.display_name || level.name}
            </span>
            <span className="ml-auto text-xs text-muted-foreground">
              {level.source}
            </span>
          </div>
        ))}
      </div>
    </div>
  )
}
