import type { SaveStatus } from '@/hooks/useAutoSave'

// Unobtrusive auto-save status indicator: nothing on idle, "Saving…" in flight,
// a faint "Saved" on success, red "Save failed" on error (local edit is kept).
export function SaveStatusText({ status }: { status: SaveStatus }) {
  if (status === 'saving') return <span className='text-sm text-muted-foreground'>Saving…</span>
  if (status === 'saved') return <span className='text-sm text-muted-foreground/60'>Saved</span>
  if (status === 'error') return <span className='text-sm text-red-500'>Save failed</span>
  return null
}
