import { AlertTriangle, ChevronDown, ChevronUp, Info, XCircle } from 'lucide-react'
import React, { useState } from 'react'

export interface DataGap {
  gap_type: string
  severity: 'critical' | 'warning' | 'info'
  date_start: string
  date_end: string
  description: string
  impact: string
  recommendation: string
  count?: number
}

export interface GapReport {
  status: 'ok' | 'warning' | 'blocked'
  message: string
  date_range?: {
    start: string
    end: string
  }
  summary: {
    total_gaps: number
    critical: number
    warning: number
    info: number
  }
  gaps: {
    alerts: DataGap[]
    price_snapshots: DataGap[]
    levels: DataGap[]
  }
}

interface DataGapWarningProps {
  gapReport: GapReport
  onDismiss?: () => void
  className?: string
}

const SeverityIcon: React.FC<{ severity: 'critical' | 'warning' | 'info' }> = ({ severity }) => {
  switch (severity) {
    case 'critical':
      return <XCircle className='h-5 w-5 text-red-500' />
    case 'warning':
      return <AlertTriangle className='h-5 w-5 text-yellow-500' />
    case 'info':
      return <Info className='h-5 w-5 text-blue-500' />
  }
}

const severityColors = {
  critical: 'bg-red-50 border-red-300 dark:bg-red-950/30 dark:border-red-800',
  warning: 'bg-yellow-50 border-yellow-300 dark:bg-yellow-950/30 dark:border-yellow-800',
  info: 'bg-blue-50 border-blue-300 dark:bg-blue-950/30 dark:border-blue-800',
}

const severityTextColors = {
  critical: 'text-red-800 dark:text-red-300',
  warning: 'text-yellow-800 dark:text-yellow-300',
  info: 'text-blue-800 dark:text-blue-300',
}

const GapTypeLabel: Record<string, string> = {
  alerts: 'Alerts',
  price_snapshots: 'Price Snapshots',
  levels: 'Indicator Levels',
}

export const DataGapWarning: React.FC<DataGapWarningProps> = ({
  gapReport,
  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  onDismiss,
  className = '',
}) => {
  const [expanded, setExpanded] = useState(false)

  if (gapReport.status === 'ok' || !gapReport.summary || gapReport.summary.total_gaps === 0) {
    return null
  }

  // Safety check for gaps field
  if (!gapReport.gaps) {
    return (
      <div className='border-2 rounded-lg p-4 bg-yellow-50 border-yellow-300 dark:bg-yellow-950/30 dark:border-yellow-800'>
        <p className='text-sm text-yellow-800 dark:text-yellow-300'>
          Unable to display gap details. Check console for errors.
        </p>
      </div>
    )
  }

  // eslint-disable-next-line @typescript-eslint/no-unused-vars
  const allGaps = [
    ...gapReport.gaps.alerts,
    ...gapReport.gaps.price_snapshots,
    ...gapReport.gaps.levels,
  ]

  const statusSeverity: 'critical' | 'warning' | 'info' = gapReport.status === 'blocked'
    ? 'critical'
    : 'warning'

  return (
    <div
      className={`border-2 rounded-lg p-4 ${severityColors[statusSeverity]} ${className}`}
      role='alert'
    >
      {/* Header */}
      <div className='flex items-start justify-between'>
        <div className='flex items-start gap-3 flex-1'>
          <SeverityIcon severity={statusSeverity} />
          <div className='flex-1'>
            <h3 className={`font-semibold text-lg ${severityTextColors[statusSeverity]}`}>
              {gapReport.status === 'blocked'
                ? 'Data Gaps Detected - Cannot Proceed'
                : 'Data Quality Warning'}
            </h3>
            <p className={`text-sm mt-1 ${severityTextColors[statusSeverity]}`}>
              {gapReport.message}
            </p>

            {/* Summary */}
            {gapReport.summary && (
              <div className='mt-2 flex flex-wrap gap-3 text-sm'>
                {gapReport.summary.critical > 0 && (
                  <span className='flex items-center gap-1'>
                    <XCircle className='h-4 w-4 text-red-500' />
                    <span className='font-medium'>{gapReport.summary.critical}</span> critical
                  </span>
                )}
                {gapReport.summary.warning > 0 && (
                  <span className='flex items-center gap-1'>
                    <AlertTriangle className='h-4 w-4 text-yellow-500' />
                    <span className='font-medium'>{gapReport.summary.warning}</span> warnings
                  </span>
                )}
                {gapReport.summary.info > 0 && (
                  <span className='flex items-center gap-1'>
                    <Info className='h-4 w-4 text-blue-500' />
                    <span className='font-medium'>{gapReport.summary.info}</span> info
                  </span>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Expand/Collapse button */}
        <button
          onClick={() => setExpanded(!expanded)}
          className={`ml-2 p-1 rounded hover:bg-black/5 dark:hover:bg-white/5 ${
            severityTextColors[statusSeverity]
          }`}
          aria-label={expanded ? 'Collapse details' : 'Expand details'}
        >
          {expanded ? <ChevronUp className='h-5 w-5' /> : <ChevronDown className='h-5 w-5' />}
        </button>
      </div>

      {/* Expanded Details */}
      {expanded && (
        <div className='mt-4 space-y-3'>
          {Object.entries(gapReport.gaps).map(([gapType, gaps]) => {
            if (gaps.length === 0) return null

            return (
              <div key={gapType} className='border-t pt-3 border-gray-300 dark:border-gray-700'>
                <h4 className={`font-medium text-sm mb-2 ${severityTextColors[statusSeverity]}`}>
                  {GapTypeLabel[gapType]} ({gaps.length})
                </h4>

                <div className='space-y-2'>
                  {gaps.map((gap, index) => (
                    <div
                      key={index}
                      className='bg-white/50 dark:bg-black/20 rounded p-3 text-sm space-y-1'
                    >
                      <div className='flex items-start gap-2'>
                        <SeverityIcon severity={gap.severity} />
                        <div className='flex-1'>
                          <p className='font-medium text-gray-900 dark:text-gray-100'>
                            {gap.description}
                          </p>
                          <p className='text-gray-700 dark:text-gray-300 mt-1'>
                            <span className='font-medium'>Impact:</span> {gap.impact}
                          </p>
                          <p className='text-gray-700 dark:text-gray-300 mt-1'>
                            <span className='font-medium'>Recommendation:</span>{' '}
                            {gap.recommendation}
                          </p>
                          <p className='text-xs text-gray-500 dark:text-gray-400 mt-1'>
                            Date range: {gap.date_start} to {gap.date_end}
                            {gap.count !== null && gap.count !== undefined
                              && ` • Count: ${gap.count}`}
                          </p>
                        </div>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {/* Action guidance */}
      {gapReport.status === 'blocked' && (
        <div className='mt-3 text-sm bg-red-100 dark:bg-red-900/30 rounded p-2 text-red-900 dark:text-red-200'>
          <strong>Action required:</strong> Please ingest missing data before starting{' '}
          {gapReport.status === 'blocked' ? 'replay' : 'test'}. Critical gaps must be resolved to
          proceed.
        </div>
      )}
    </div>
  )
}

export default DataGapWarning
