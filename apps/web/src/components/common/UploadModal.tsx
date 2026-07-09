import { api } from '@/api/client'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { AlertCircle, CheckCircle, FileText, Upload, X } from 'lucide-react'
import { useRef, useState } from 'react'
import { toast } from 'sonner'

interface UploadModalProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  onSuccess?: (dateRange: { start: string; end: string }) => void
}

interface CoverageRow {
  ticker: string
  source: string
  name: string
  csv_rows: number
  csv_median_spacing_s: number
  live_rows_in_range: number
  rows_that_would_insert: number
}

interface PreviewData {
  filename: string
  data_type: string
  total_rows: number
  date_range: { start: string; end: string }
  sample_rows: Record<string, string>[]
  settings: Record<string, string> | null
  coverage: CoverageRow[]
}

interface UploadResult {
  filename: string
  data_type: string
  total_rows: number
  inserted: number
  skipped_already_covered: number
  skipped_duplicates: number
  skipped_zero_price: number
  errors: number
  date_range: { start: string; end: string }
}

function formatSpacing(seconds: number): string {
  if (seconds >= 86400) return `${Math.round(seconds / 86400)}d`
  if (seconds >= 3600) return `${Math.round(seconds / 3600)}h`
  if (seconds >= 60) return `${Math.round(seconds / 60)}m`
  return `${seconds}s`
}

export function UploadModal({ open, onOpenChange, onSuccess }: UploadModalProps) {
  const [file, setFile] = useState<File | null>(null)
  const [preview, setPreview] = useState<PreviewData | null>(null)
  const [result, setResult] = useState<UploadResult | null>(null)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const fileInputRef = useRef<HTMLInputElement>(null)

  const reset = () => {
    setFile(null)
    setPreview(null)
    setResult(null)
    setError(null)
    if (fileInputRef.current) {
      fileInputRef.current.value = ''
    }
  }

  const handleClose = () => {
    reset()
    onOpenChange(false)
  }

  const handleFileSelect = async (e: React.ChangeEvent<HTMLInputElement>) => {
    const selectedFile = e.target.files?.[0]
    if (!selectedFile) return

    setFile(selectedFile)
    setError(null)
    setPreview(null)
    setResult(null)
    setLoading(true)

    try {
      const previewData = await api.previewBackfillUpload(selectedFile)
      setPreview(previewData)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to preview file')
    } finally {
      setLoading(false)
    }
  }

  const handleUpload = async () => {
    if (!file) return

    setLoading(true)
    setError(null)

    try {
      const uploadResult = await api.uploadBackfill(file)
      setResult(uploadResult)
      toast.success(`Imported ${uploadResult.inserted} rows (${uploadResult.data_type})`)
      onSuccess?.(uploadResult.date_range)
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to upload file')
    } finally {
      setLoading(false)
    }
  }

  const handleDrop = (e: React.DragEvent) => {
    e.preventDefault()
    const droppedFile = e.dataTransfer.files[0]
    if (droppedFile && droppedFile.name.endsWith('.csv')) {
      // Simulate file input change
      const dataTransfer = new DataTransfer()
      dataTransfer.items.add(droppedFile)
      if (fileInputRef.current) {
        fileInputRef.current.files = dataTransfer.files
        handleFileSelect(
          { target: { files: dataTransfer.files } } as React.ChangeEvent<HTMLInputElement>,
        )
      }
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent className='max-w-2xl'>
        <DialogHeader>
          <DialogTitle className='flex items-center gap-2'>
            <Upload className='w-5 h-5' />
            Upload CSV
          </DialogTitle>
        </DialogHeader>

        <div className='space-y-4'>
          {/* File Drop Zone */}
          {!result && (
            <div
              className='border-2 border-dashed rounded-lg p-8 text-center cursor-pointer hover:border-primary/50 transition-colors'
              onClick={() => fileInputRef.current?.click()}
              onDragOver={(e) => e.preventDefault()}
              onDrop={handleDrop}
            >
              <input
                ref={fileInputRef}
                type='file'
                accept='.csv'
                className='hidden'
                onChange={handleFileSelect}
              />
              {file
                ? (
                  <div className='flex items-center justify-center gap-2 text-muted-foreground'>
                    <FileText className='w-5 h-5' />
                    <span>{file.name}</span>
                    <button
                      onClick={(e) => {
                        e.stopPropagation()
                        reset()
                      }}
                      className='ml-2 text-red-500 hover:text-red-700'
                    >
                      <X className='w-4 h-4' />
                    </button>
                  </div>
                )
                : (
                  <div className='text-muted-foreground'>
                    <Upload className='w-8 h-8 mx-auto mb-2 opacity-50' />
                    <p>Drop a CSV file here or click to browse</p>
                    <p className='text-xs mt-1'>TradingView Pine Logs format</p>
                  </div>
                )}
            </div>
          )}

          {/* Loading */}
          {loading && (
            <div className='text-center py-4 text-muted-foreground'>
              Processing...
            </div>
          )}

          {/* Error */}
          {error && (
            <div className='bg-red-500/10 border border-red-500/30 rounded-lg p-4 text-red-500 flex items-start gap-2'>
              <AlertCircle className='w-5 h-5 mt-0.5 flex-shrink-0' />
              <span>{error}</span>
            </div>
          )}

          {/* Preview */}
          {preview && !result && (
            <div className='space-y-4'>
              <div className='grid grid-cols-3 gap-4 text-sm'>
                <div>
                  <span className='text-muted-foreground'>Detected:</span>
                  <span className='ml-2 font-medium'>{preview.data_type}</span>
                </div>
                <div>
                  <span className='text-muted-foreground'>Rows:</span>
                  <span className='ml-2 font-medium'>{preview.total_rows}</span>
                </div>
                <div>
                  <span className='text-muted-foreground'>Date range:</span>
                  <span className='ml-2 font-medium'>
                    {preview.date_range.start} to {preview.date_range.end}
                  </span>
                </div>
              </div>

              {preview.coverage.length > 0 && (
                <div className='border rounded-lg overflow-hidden'>
                  <div className='bg-muted px-3 py-2 text-xs font-medium text-muted-foreground'>
                    Coverage — rows already carried by the live feed are skipped
                  </div>
                  <div className='max-h-48 overflow-auto'>
                    <table className='w-full text-xs'>
                      <thead className='bg-muted/50 sticky top-0'>
                        <tr>
                          <th className='px-2 py-1 text-left font-medium'>Level</th>
                          <th className='px-2 py-1 text-right font-medium'>CSV rows</th>
                          <th className='px-2 py-1 text-right font-medium'>Spacing</th>
                          <th className='px-2 py-1 text-right font-medium'>Live rows</th>
                          <th className='px-2 py-1 text-right font-medium'>Will insert</th>
                        </tr>
                      </thead>
                      <tbody>
                        {preview.coverage.map((c) => (
                          <tr key={`${c.ticker}-${c.source}-${c.name}`} className='border-t'>
                            <td className='px-2 py-1'>
                              {c.ticker} {c.name}
                            </td>
                            <td className='px-2 py-1 text-right'>{c.csv_rows}</td>
                            <td className='px-2 py-1 text-right'>
                              {formatSpacing(c.csv_median_spacing_s)}
                            </td>
                            <td className='px-2 py-1 text-right'>{c.live_rows_in_range}</td>
                            <td
                              className={`px-2 py-1 text-right font-medium ${
                                c.rows_that_would_insert === 0
                                  ? 'text-muted-foreground'
                                  : 'text-green-600'
                              }`}
                            >
                              {c.rows_that_would_insert}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {/* Sample rows table */}
              <div className='border rounded-lg overflow-hidden'>
                <div className='bg-muted px-3 py-2 text-xs font-medium text-muted-foreground'>
                  Preview (first {Math.min(10, preview.sample_rows.length)} rows)
                </div>
                <div className='max-h-48 overflow-auto'>
                  <table className='w-full text-xs'>
                    <thead className='bg-muted/50 sticky top-0'>
                      <tr>
                        {preview.sample_rows[0]
                          && Object.keys(preview.sample_rows[0]).map((key) => (
                            <th key={key} className='px-2 py-1 text-left font-medium'>
                              {key}
                            </th>
                          ))}
                      </tr>
                    </thead>
                    <tbody>
                      {preview.sample_rows.map((row, i) => (
                        <tr key={i} className='border-t'>
                          {Object.values(row).map((val, j) => (
                            <td key={j} className='px-2 py-1 truncate max-w-[150px]'>
                              {val}
                            </td>
                          ))}
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </div>
            </div>
          )}

          {/* Result */}
          {result && (
            <div className='bg-green-500/10 border border-green-500/30 rounded-lg p-4 space-y-2'>
              <div className='flex items-center gap-2 text-green-600 font-medium'>
                <CheckCircle className='w-5 h-5' />
                Upload Complete
              </div>
              <div className='grid grid-cols-2 gap-2 text-sm'>
                <div>
                  <span className='text-muted-foreground'>Inserted:</span>
                  <span className='ml-2 font-medium text-green-600'>{result.inserted}</span>
                </div>
                <div>
                  <span className='text-muted-foreground'>Duplicates skipped:</span>
                  <span className='ml-2 font-medium'>{result.skipped_duplicates}</span>
                </div>
                {result.skipped_already_covered > 0 && (
                  <div>
                    <span className='text-muted-foreground'>Already covered:</span>
                    <span className='ml-2 font-medium'>{result.skipped_already_covered}</span>
                  </div>
                )}
                {result.skipped_zero_price > 0 && (
                  <div>
                    <span className='text-muted-foreground'>Zero-price skipped:</span>
                    <span className='ml-2 font-medium'>{result.skipped_zero_price}</span>
                  </div>
                )}
                {result.errors > 0 && (
                  <div>
                    <span className='text-muted-foreground'>Parse errors:</span>
                    <span className='ml-2 font-medium text-red-500'>{result.errors}</span>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>

        <DialogFooter>
          {result ? <Button onClick={handleClose}>Done</Button> : (
            <>
              <Button variant='outline' onClick={handleClose}>
                Cancel
              </Button>
              <Button
                onClick={handleUpload}
                disabled={!preview || loading}
              >
                {loading ? 'Uploading...' : 'Upload'}
              </Button>
            </>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
