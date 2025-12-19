import { useState } from 'react'
import { AlertTriangle, X } from 'lucide-react'
import { useErrorStore } from '@/stores/useErrorStore'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Button } from '@/components/ui/button'

export function ErrorIndicator() {
  const { errors, clearErrors, getErrorCount } = useErrorStore()
  const [showDetails, setShowDetails] = useState(false)
  const errorCount = getErrorCount()

  if (errorCount === 0) return null

  return (
    <div className="relative">
      <button
        onClick={() => setShowDetails(!showDetails)}
        className="flex items-center gap-1.5 text-xs font-medium text-destructive hover:text-destructive/80 cursor-pointer transition-colors"
        title={`${errorCount} server error${errorCount > 1 ? 's' : ''} - click to view`}
      >
        <AlertTriangle size={14} className="animate-pulse" />
        <span>Errors ({errorCount})</span>
      </button>

      {showDetails && (
        <>
          {/* Backdrop */}
          <div
            className="fixed inset-0 z-40"
            onClick={() => setShowDetails(false)}
          />

          {/* Error Details Card */}
          <Card className="absolute right-0 top-8 z-50 w-96 max-h-96 overflow-auto">
            <CardHeader className="flex flex-row items-center justify-between space-y-0 pb-3">
              <CardTitle className="text-sm font-medium text-destructive">
                Server Errors ({errorCount})
              </CardTitle>
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  onClick={clearErrors}
                  className="h-6 text-xs"
                >
                  Clear All
                </Button>
                <button
                  onClick={() => setShowDetails(false)}
                  className="text-muted-foreground hover:text-foreground"
                >
                  <X size={16} />
                </button>
              </div>
            </CardHeader>
            <CardContent className="space-y-3">
              {errors.map((error, index) => (
                <div
                  key={index}
                  className="border-l-2 border-destructive pl-3 py-2 text-sm"
                >
                  <div className="font-mono text-xs text-muted-foreground mb-1">
                    {new Date(error.timestamp).toLocaleTimeString()}
                  </div>
                  <div className="text-destructive break-words">
                    {error.message}
                  </div>
                </div>
              ))}
            </CardContent>
          </Card>
        </>
      )}
    </div>
  )
}
