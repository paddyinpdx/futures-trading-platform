import { formatExitReason } from '@/utils/exitReasons'
import { describe, expect, it } from 'vitest'

// formatLevelDisplayName translates the raw level key to its UI label via
// LEVEL_DISPLAY_NAMES (e.g. 'D8EMA' → 'Daily 8 EMA', 'custom' → 'Custom TP').
// The B3.5 offset suffix is preserved verbatim after the translated name.

describe('formatExitReason', () => {
  it('formats tp:<level> without offset (legacy data)', () => {
    expect(formatExitReason('tp:D8EMA')).toBe('Daily 8 EMA')
  })

  it('formats tp:<level> with positive offset', () => {
    expect(formatExitReason('tp:D8EMA (+0.05)')).toBe('Daily 8 EMA (+0.05)')
  })

  it('formats tp:<level> with negative offset', () => {
    expect(formatExitReason('tp:D8EMA (-2.50)')).toBe('Daily 8 EMA (-2.50)')
  })

  it('formats tp:custom with offset', () => {
    expect(formatExitReason('tp:custom (-12.50)')).toBe('Custom TP (-12.50)')
  })

  it('formats bare tp:custom without offset', () => {
    expect(formatExitReason('tp:custom')).toBe('Custom TP')
  })

  it('preserves zone level names with offset', () => {
    expect(formatExitReason('tp:fvg_supply_bottom (+1.25)')).toBe(
      'Supply Zone Bottom (+1.25)',
    )
  })

  it('preserves existing label map entries', () => {
    expect(formatExitReason('stop_loss')).toBe('Stop Loss')
    expect(formatExitReason('tighten_on_tp')).toBe('Tighten on TP')
  })

  it('formats fixed_tp1/fixed_tp2 as Fixed TP (slot identity dropped)', () => {
    expect(formatExitReason('tp:fixed_tp1')).toBe('Fixed TP')
    expect(formatExitReason('tp:fixed_tp2')).toBe('Fixed TP')
  })

  it('formats fixed_tp slots with offset suffix', () => {
    expect(formatExitReason('tp:fixed_tp1 (+0.50)')).toBe('Fixed TP (+0.50)')
    expect(formatExitReason('tp:fixed_tp2 (-1.25)')).toBe('Fixed TP (-1.25)')
  })
})
