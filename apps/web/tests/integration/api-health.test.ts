/**
 * Integration tests for API health and system status
 * Tests hit the real test backend at localhost:8100
 */
import { beforeAll, describe, expect, it } from 'vitest'
import { checkTestBackend, TEST_API_BASE } from '../utils'

describe('API Health', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error(
        'Test backend not available at ' + TEST_API_BASE
          + '. Start it with: docker-compose -f docker-compose.test.yml up -d',
      )
    }
  })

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

  it('should return accounts list', async () => {
    const response = await fetch(`${TEST_API_BASE}/accounts`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('accounts')
    expect(Array.isArray(data.accounts)).toBe(true)
    expect(data).toHaveProperty('active_account')
  })
})
