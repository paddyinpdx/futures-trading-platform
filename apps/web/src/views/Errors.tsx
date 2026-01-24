import { useEffect, useState } from 'react'
import { Card, CardContent } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { useErrorStore, type ServerError } from '@/stores/useErrorStore'
import { api } from '@/api/client'
import { RefreshCw, Trash2, ChevronDown, ChevronRight, AlertTriangle, AlertCircle, AlertOctagon } from 'lucide-react'
import type { ErrorSeverity } from '@/types/events'

// Severity badge component
function SeverityBadge({ severity }: { severity?: ErrorSeverity }) {
  const baseClasses = 'px-2 py-0.5 rounded text-xs font-medium uppercase'

  switch (severity) {
    case 'critical':
      return (
        <span className={`${baseClasses} bg-red-600 text-white`}>
          <AlertOctagon className="w-3 h-3 inline mr-1" />
          Critical
        </span>
      )
    case 'error':
      return (
        <span className={`${baseClasses} bg-orange-600 text-white`}>
          <AlertCircle className="w-3 h-3 inline mr-1" />
          Error
        </span>
      )
    case 'warning':
      return (
        <span className={`${baseClasses} bg-yellow-600 text-white`}>
          <AlertTriangle className="w-3 h-3 inline mr-1" />
          Warning
        </span>
      )
    default:
      return (
        <span className={`${baseClasses} bg-gray-600 text-white`}>
          Unknown
        </span>
      )
  }
}

// Error row component with expandable details
function ErrorRow({ error, onDelete }: { error: ServerError; onDelete: (timestamp: string) => void }) {
  const [expanded, setExpanded] = useState(false)

  const hasDetails = error.traceback || error.details || error.error_code

  return (
    <div className="border-b border-border last:border-b-0">
      {/* Main row */}
      <div
        className={`flex items-center gap-4 p-3 ${hasDetails ? 'cursor-pointer hover:bg-muted/50' : ''}`}
        onClick={() => hasDetails && setExpanded(!expanded)}
      >
        {/* Expand icon */}
        <div className="w-5 flex-shrink-0">
          {hasDetails ? (
            expanded ? (
              <ChevronDown className="w-4 h-4 text-muted-foreground" />
            ) : (
              <ChevronRight className="w-4 h-4 text-muted-foreground" />
            )
          ) : null}
        </div>

        {/* Timestamp */}
        <div className="w-32 flex-shrink-0 text-xs text-muted-foreground font-mono">
          {new Date(error.timestamp).toLocaleString('en-US', {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit',
            second: '2-digit',
            hour12: true,
          })}
        </div>

        {/* Severity */}
        <div className="w-24 flex-shrink-0">
          <SeverityBadge severity={error.severity} />
        </div>

        {/* Context */}
        <div className="w-32 flex-shrink-0 text-sm text-muted-foreground">
          {error.context || '-'}
        </div>

        {/* Message */}
        <div className="flex-1 text-sm truncate" title={error.message}>
          {error.message}
        </div>

        {/* Delete button */}
        <Button
          variant="ghost"
          size="sm"
          onClick={(e) => {
            e.stopPropagation()
            onDelete(error.timestamp)
          }}
          className="flex-shrink-0 text-muted-foreground hover:text-destructive"
        >
          <Trash2 className="w-4 h-4" />
        </Button>
      </div>

      {/* Expanded details */}
      {expanded && hasDetails && (
        <div className="px-3 pb-3 ml-9 space-y-3 bg-muted/30">
          {/* Error code */}
          {error.error_code && (
            <div>
              <span className="text-xs font-medium text-muted-foreground">Error Code: </span>
              <code className="text-xs bg-muted px-1.5 py-0.5 rounded">{error.error_code}</code>
            </div>
          )}

          {/* Details */}
          {error.details && Object.keys(error.details).length > 0 && (
            <div>
              <span className="text-xs font-medium text-muted-foreground block mb-1">Details:</span>
              <pre className="text-xs bg-muted p-2 rounded overflow-x-auto">
                {JSON.stringify(error.details, null, 2)}
              </pre>
            </div>
          )}

          {/* Traceback */}
          {error.traceback && (
            <div>
              <span className="text-xs font-medium text-muted-foreground block mb-1">Traceback:</span>
              <pre className="text-xs bg-muted p-2 rounded overflow-x-auto whitespace-pre-wrap font-mono">
                {error.traceback}
              </pre>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

export function Errors() {
  const { errors, clearErrors, deleteError, markAllRead } = useErrorStore()
  const [loading, setLoading] = useState(false)
  const [severityFilter, setSeverityFilter] = useState<string>('')
  const [contextFilter, setContextFilter] = useState<string>('')

  // Mark all as read when viewing the errors tab
  useEffect(() => {
    markAllRead()
  }, [markAllRead])

  // Fetch errors from API on mount (to get persisted errors)
  const fetchErrors = async () => {
    setLoading(true)
    try {
      const response = await api.getErrors({
        limit: 100,
        severity: severityFilter || undefined,
        context: contextFilter || undefined,
      })
      // Note: We don't overwrite the store - API errors are historical,
      // store errors are from current session. Both are valuable.
      console.log(`Fetched ${response.count} errors from API`)
    } catch (error) {
      console.error('Failed to fetch errors:', error)
    } finally {
      setLoading(false)
    }
  }

  useEffect(() => {
    fetchErrors()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [severityFilter, contextFilter])

  // Filter errors
  const filteredErrors = errors.filter((error) => {
    if (severityFilter && error.severity !== severityFilter) return false
    if (contextFilter && error.context !== contextFilter) return false
    return true
  })

  // Get unique contexts for filter dropdown
  const contexts = [...new Set(errors.map((e) => e.context).filter(Boolean))] as string[]

  return (
    <div className="space-y-6">
      {/* Header */}
      <div className="flex items-center justify-between">
        <h2 className="text-2xl font-bold">System Errors</h2>
        <div className="flex items-center gap-2">
          <Button
            variant="outline"
            size="sm"
            onClick={fetchErrors}
            disabled={loading}
          >
            <RefreshCw className={`w-4 h-4 mr-1 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </Button>
          <Button
            variant="outline"
            size="sm"
            onClick={clearErrors}
            disabled={errors.length === 0}
            className="text-destructive hover:text-destructive"
          >
            <Trash2 className="w-4 h-4 mr-1" />
            Clear All
          </Button>
        </div>
      </div>

      {/* Filters */}
      <div className="flex items-center gap-4">
        {/* Severity filter */}
        <div className="flex items-center gap-2">
          <span className="text-sm text-muted-foreground">Severity:</span>
          <select
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
            className="px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer"
          >
            <option value="">All</option>
            <option value="critical">Critical</option>
            <option value="error">Error</option>
            <option value="warning">Warning</option>
          </select>
        </div>

        {/* Context filter */}
        <div className="flex items-center gap-2">
          <span className="text-sm text-muted-foreground">Context:</span>
          <select
            value={contextFilter}
            onChange={(e) => setContextFilter(e.target.value)}
            className="px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer"
          >
            <option value="">All</option>
            {contexts.map((ctx) => (
              <option key={ctx} value={ctx}>
                {ctx}
              </option>
            ))}
          </select>
        </div>

        {/* Count */}
        <span className="text-sm text-muted-foreground ml-auto">
          {filteredErrors.length} error{filteredErrors.length !== 1 ? 's' : ''}
        </span>
      </div>

      {/* Errors table */}
      {filteredErrors.length === 0 ? (
        <Card>
          <CardContent className="flex flex-col items-center justify-center h-32 gap-2">
            <p className="text-lg text-muted-foreground text-center">
              {errors.length === 0
                ? 'No errors recorded in this session'
                : 'No errors match your filters'}
            </p>
          </CardContent>
        </Card>
      ) : (
        <Card>
          {/* Table header */}
          <div className="flex items-center gap-4 p-3 bg-muted/50 border-b border-border text-xs font-medium text-muted-foreground uppercase">
            <div className="w-5 flex-shrink-0"></div>
            <div className="w-32 flex-shrink-0">Timestamp</div>
            <div className="w-24 flex-shrink-0">Severity</div>
            <div className="w-32 flex-shrink-0">Context</div>
            <div className="flex-1">Message</div>
            <div className="w-10 flex-shrink-0"></div>
          </div>

          {/* Error rows */}
          <div className="max-h-[600px] overflow-y-auto">
            {filteredErrors.map((error) => (
              <ErrorRow
                key={error.timestamp}
                error={error}
                onDelete={deleteError}
              />
            ))}
          </div>
        </Card>
      )}
    </div>
  )
}
