/**
 * Integration tests for levels and zones API
 * Tests hit the real test backend at localhost:8100
 */
import { expect, it } from 'vitest'
import { describeIntegration, TEST_API_BASE } from '../utils'

describeIntegration('Levels API', () => {
  it('should return current levels for SPX', async () => {
    const response = await fetch(`${TEST_API_BASE}/levels/current?ticker=SPX`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('items')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.items)).toBe(true)
  })

  it('should return levels with correct structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/levels/current?ticker=SPX`)
    const data = await response.json()

    // Check structure if any levels exist
    if (data.items.length > 0) {
      const level = data.items[0]
      expect(level).toHaveProperty('name')
      expect(level).toHaveProperty('price')
    }
  })
})

describeIntegration('Zones API', () => {
  it('should return current zones for SPX', async () => {
    const response = await fetch(`${TEST_API_BASE}/zones/current?ticker=SPX`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('items')
    expect(data).toHaveProperty('count')
    expect(Array.isArray(data.items)).toBe(true)
  })

  it('should return zones with correct structure', async () => {
    const response = await fetch(`${TEST_API_BASE}/zones/current?ticker=SPX`)
    const data = await response.json()

    // Check structure if any zones exist
    if (data.items.length > 0) {
      const zone = data.items[0]
      expect(zone).toHaveProperty('zone_type')
      expect(zone).toHaveProperty('top')
      expect(zone).toHaveProperty('bottom')
      expect(zone).toHaveProperty('timestamp')
    }
  })
})
