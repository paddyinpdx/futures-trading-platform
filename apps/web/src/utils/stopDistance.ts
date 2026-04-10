export function stopDistance(
  direction: 'long' | 'short',
  entryPrice: number,
  stopPrice: number,
): { value: number; label: string; protecting: boolean } {
  const value = direction === 'long'
    ? stopPrice - entryPrice
    : entryPrice - stopPrice
  const prefix = value >= 0 ? '+' : ''
  return {
    value,
    label: `${prefix}${value.toFixed(1)} pts`,
    protecting: value >= 0,
  }
}
