import { api } from '@/api/client'
import { Button } from '@/components/ui/button'
import { Card, CardContent } from '@/components/ui/card'
import { type ServerError, useErrorStore } from '@/stores/useErrorStore'
import type { ErrorSeverity } from '@/types/events'
import {
  AlertCircle,
  AlertOctagon,
  AlertTriangle,
  ChevronDown,
  ChevronRight,
  RefreshCw,
  Trash2,
} from 'lucide-react'
import { useEffect, useState } from 'react'

// Severity badge component
function SeverityBadge({ severity }: { severity?: ErrorSeverity }) {
  const baseClasses =
    'inline-flex items-center gap-1 px-2 py-0.5 rounded text-xs font-medium uppercase'

  switch (severity) {
    case 'critical':
      return (
        <span className={`${baseClasses} bg-red-600 text-white`}>
          <AlertOctagon className='w-3 h-3' />
          Critical
        </span>
      )
    case 'error':
      return (
        <span className={`${baseClasses} bg-orange-600 text-white`}>
          <AlertCircle className='w-3 h-3' />
          Error
        </span>
      )
    case 'warning':
      return (
        <span className={`${baseClasses} bg-yellow-600 text-white`}>
          <AlertTriangle className='w-3 h-3' />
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
function ErrorRow({ error, onDelete }: { error: ServerError; onDelete: (id: string) => void }) {
  const [expanded, setExpanded] = useState(false)

  const hasDetails = error.traceback || error.details || error.error_code
  const count = error.count || 1

  return (
    <div className='border-b border-border last:border-b-0'>
      {/* Main row */}
      <div
        className={`flex items-center gap-4 p-3 ${
          hasDetails ? 'cursor-pointer hover:bg-muted/50' : ''
        }`}
        onClick={() => hasDetails && setExpanded(!expanded)}
      >
        {/* Expand icon */}
        <div className='w-5 flex-shrink-0'>
          {hasDetails
            ? (
              expanded
                ? <ChevronDown className='w-4 h-4 text-muted-foreground' />
                : <ChevronRight className='w-4 h-4 text-muted-foreground' />
            )
            : null}
        </div>

        {/* Count */}
        <div className='w-12 flex-shrink-0 text-center'>
          {count > 1
            ? (
              <span className='inline-flex items-center justify-center min-w-[24px] px-1.5 py-0.5 bg-muted rounded-full text-xs font-medium'>
                {count}×
              </span>
            )
            : <span className='text-xs text-muted-foreground'>1</span>}
        </div>

        {/* Timestamp (most recent) */}
        <div className='w-44 flex-shrink-0 text-xs text-muted-foreground font-mono whitespace-nowrap'>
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
        <div className='w-24 flex-shrink-0'>
          <SeverityBadge severity={error.severity} />
        </div>

        {/* Context */}
        <div className='w-32 flex-shrink-0 text-sm text-muted-foreground'>
          {error.context || '-'}
        </div>

        {/* Message */}
        <div className='flex-1 text-sm truncate' title={error.message}>
          {error.message}
        </div>

        {/* Delete button */}
        <Button
          variant='ghost'
          size='sm'
          onClick={(e) => {
            e.stopPropagation()
            if (error.id) onDelete(error.id)
          }}
          disabled={!error.id}
          className='flex-shrink-0 text-muted-foreground hover:text-destructive'
        >
          <Trash2 className='w-4 h-4' />
        </Button>
      </div>

      {/* Expanded details */}
      {expanded && hasDetails && (
        <div className='px-3 pb-3 ml-9 space-y-3 bg-muted/30'>
          {/* Error code */}
          {error.error_code && (
            <div>
              <span className='text-xs font-medium text-muted-foreground'>Error Code:</span>
              <code className='text-xs bg-muted px-1.5 py-0.5 rounded'>{error.error_code}</code>
            </div>
          )}

          {/* Details */}
          {error.details && Object.keys(error.details).length > 0 && (
            <div>
              <span className='text-xs font-medium text-muted-foreground block mb-1'>Details:</span>
              <pre className='text-xs bg-muted p-2 rounded overflow-x-auto'>
                {JSON.stringify(error.details, null, 2)}
              </pre>
            </div>
          )}

          {/* Traceback */}
          {error.traceback && (
            <div>
              <span className='text-xs font-medium text-muted-foreground block mb-1'>
                Traceback:
              </span>
              <pre className='text-xs bg-muted p-2 rounded overflow-x-auto whitespace-pre-wrap font-mono'>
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
  const { errors, clearErrors, markAllRead } = useErrorStore()
  const [loading, setLoading] = useState(false)
  const [severityFilter, setSeverityFilter] = useState<string>('')
  const [contextFilter, setContextFilter] = useState<string>('')

  // Mark all as read when viewing the errors tab
  useEffect(() => {
    markAllRead()
  }, [markAllRead])

  // Dismiss a single error via API
  const handleDeleteError = async (errorId: string) => {
    try {
      await api.dismissError(errorId)
      fetchErrors() // Refresh from API
    } catch (error) {
      console.error('Failed to dismiss error:', error)
    }
  }

  // Dismiss all errors via API
  const handleClearAll = async () => {
    try {
      await api.dismissAllErrors()
      clearErrors() // Clear local store immediately
      fetchErrors() // Then refresh from API to confirm
    } catch (error) {
      console.error('Failed to dismiss all errors:', error)
    }
  }

  // Fetch errors from API on mount (to get persisted errors)
  const fetchErrors = async () => {
    setLoading(true)
    try {
      const response = await api.getErrors({
        limit: 100,
        severity: severityFilter || undefined,
        context: contextFilter || undefined,
        grouped: true,
      })
      // Replace store with API errors (they include recent session errors that were persisted)
      clearErrors()
      if (response.errors && response.errors.length > 0) {
        // Add errors in reverse order so newest are first
        for (const apiError of response.errors.reverse()) {
          useErrorStore.getState().addError({
            id: apiError.id,
            message: apiError.message,
            timestamp: apiError.created_at,
            context: apiError.context ?? undefined,
            severity: apiError.severity as ErrorSeverity,
            error_code: apiError.error_code ?? undefined,
            details: apiError.details ?? undefined,
            traceback: apiError.traceback ?? undefined,
            count: apiError.count,
          })
        }
      }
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

  // Errors are already grouped by the API, just filter locally if needed
  const filteredErrors = errors.filter((error) => {
    if (severityFilter && error.severity !== severityFilter) return false
    if (contextFilter && error.context !== contextFilter) return false
    return true
  })

  // Get unique contexts for filter dropdown
  const contexts = [...new Set(errors.map((e) => e.context).filter(Boolean))] as string[]

  // Total error count (sum of all counts)
  const totalErrorCount = filteredErrors.reduce((sum, e) => sum + (e.count || 1), 0)

  return (
    <div className='space-y-6'>
      {/* Header */}
      <div className='flex items-center justify-between'>
        <h2 className='text-2xl font-bold'>System Errors</h2>
        <div className='flex items-center gap-2'>
          <Button
            variant='outline'
            size='sm'
            onClick={fetchErrors}
            disabled={loading}
          >
            <RefreshCw className={`w-4 h-4 mr-1 ${loading ? 'animate-spin' : ''}`} />
            Refresh
          </Button>
          <Button
            variant='outline'
            size='sm'
            onClick={handleClearAll}
            disabled={errors.length === 0}
            className='text-destructive hover:text-destructive'
          >
            <Trash2 className='w-4 h-4 mr-1' />
            Clear All
          </Button>
        </div>
      </div>

      {/* Filters */}
      <div className='flex items-center gap-4'>
        {/* Severity filter */}
        <div className='flex items-center gap-2'>
          <span className='text-sm text-muted-foreground'>Severity:</span>
          <select
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value)}
            className='px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer'
          >
            <option value=''>All</option>
            <option value='critical'>Critical</option>
            <option value='error'>Error</option>
            <option value='warning'>Warning</option>
          </select>
        </div>

        {/* Context filter */}
        <div className='flex items-center gap-2'>
          <span className='text-sm text-muted-foreground'>Context:</span>
          <select
            value={contextFilter}
            onChange={(e) => setContextFilter(e.target.value)}
            className='px-2 py-1.5 text-sm bg-background border border-border rounded cursor-pointer'
          >
            <option value=''>All</option>
            {contexts.map((ctx) => (
              <option key={ctx} value={ctx}>
                {ctx}
              </option>
            ))}
          </select>
        </div>

        {/* Count */}
        <span className='text-sm text-muted-foreground ml-auto'>
          {filteredErrors.length} unique error{filteredErrors.length !== 1 ? 's' : ''}
          {totalErrorCount !== filteredErrors.length && (
            <span className='text-muted-foreground/60'>({totalErrorCount} total)</span>
          )}
        </span>
      </div>

      {/* Errors table */}
      {filteredErrors.length === 0
        ? (
          <Card>
            <CardContent className='flex flex-col items-center justify-center h-32 gap-2'>
              <p className='text-lg text-muted-foreground text-center'>
                {errors.length === 0
                  ? 'No errors recorded in this session'
                  : 'No errors match your filters'}
              </p>
            </CardContent>
          </Card>
        )
        : (
          <Card>
            {/* Table header */}
            <div className='flex items-center gap-4 p-3 bg-muted/50 border-b border-border text-xs font-medium text-muted-foreground uppercase'>
              <div className='w-5 flex-shrink-0'></div>
              <div className='w-12 flex-shrink-0 text-center'>Count</div>
              <div className='w-44 flex-shrink-0'>Last Seen</div>
              <div className='w-24 flex-shrink-0'>Severity</div>
              <div className='w-32 flex-shrink-0'>Context</div>
              <div className='flex-1'>Message</div>
              <div className='w-10 flex-shrink-0'></div>
            </div>

            {/* Error rows - use calc to fill available viewport height */}
            <div className='max-h-[calc(100vh-320px)] overflow-y-auto'>
              {filteredErrors.map((error, index) => (
                <ErrorRow
                  key={`${error.message}-${error.context}-${error.severity}-${index}`}
                  error={error}
                  onDelete={handleDeleteError}
                />
              ))}
            </div>
          </Card>
        )}
    </div>
  )
}
