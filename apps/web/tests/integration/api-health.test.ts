/**
 * Integration tests for API health and system status
 * Tests hit the real test backend at localhost:8100
 */
import { expect, it } from 'vitest'
import { describeIntegration, TEST_API_BASE } from '../utils'

describeIntegration('API Health', () => {
  it('should return healthy status', async () => {
    const response = await fetch(`${TEST_API_BASE}/health`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data.status).toBe('running')
    expect(data).toHaveProperty('database_connected')
    expect(data).toHaveProperty('trading_enabled')
    expect(data).toHaveProperty('tts_available')
  })

  it('should have database connected', async () => {
    const response = await fetch(`${TEST_API_BASE}/health`)
    const data = await response.json()
    expect(data.database_connected).toBe(true)
  })

  it('should not have accounts endpoint (removed)', async () => {
    const response = await fetch(`${TEST_API_BASE}/accounts`)
    expect(response.status).toBe(404)
  })
})
