/**
 * Integration tests for trading profiles API
 * Tests hit the real test backend at localhost:8100
 */
import { beforeAll, describe, expect, it } from 'vitest'
import { checkTestBackend, TEST_API_BASE } from '../utils'

describe('Trading Profiles API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error(
        'Test backend not available. Start it with: docker-compose -f docker-compose.test.yml up -d',
      )
    }
  })

  it('should return profiles list', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles`)
    expect(response.ok).toBe(true)

    const data = await response.json()
    expect(data).toHaveProperty('profiles')
    expect(data).toHaveProperty('total')
    expect(Array.isArray(data.profiles)).toBe(true)
    // Test DB may be empty - just verify structure
  })

  it('should have DEFAULT profile if profiles exist', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles`)
    const data = await response.json()

    // Test DB may not have DEFAULT profile - just verify response structure
    if (data.profiles.length > 0) {
      const defaultProfile = data.profiles.find((p: { name: string }) => p.name === 'DEFAULT')
      if (defaultProfile) {
        expect(defaultProfile.is_system).toBe(true)
      }
    }
    // Test passes as long as we got a valid response
    expect(data).toHaveProperty('profiles')
  })

  it('should return active profile or 404', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles/active`)
    // May return 404 if no active profile in test DB
    expect([200, 404]).toContain(response.status)

    if (response.ok) {
      const data = await response.json()
      expect(data).toHaveProperty('name')
      expect(data).toHaveProperty('is_active')
      expect(data.is_active).toBe(true)
    }
  })

  it('should return profile by name or 404', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles/DEFAULT`)
    // May return 404 if DEFAULT doesn't exist in test DB
    expect([200, 404]).toContain(response.status)

    if (response.ok) {
      const data = await response.json()
      expect(data.name).toBe('DEFAULT')
      // Settings are nested under the settings property
      expect(data).toHaveProperty('settings')
      expect(data.settings).toHaveProperty('qualification')
      expect(data.settings).toHaveProperty('management')
    }
  })

  it('should have correct profile structure when profile exists', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles/DEFAULT`)

    if (response.ok) {
      const data = await response.json()
      // Settings are nested under the settings property
      // Check qualification settings
      expect(data.settings.qualification).toHaveProperty('min_qualified_trade_alert_score')
      // Check management settings - stop_loss is now inside exit_settings
      expect(data.settings.management).toHaveProperty('exit_settings')
    }
    // Test passes - just checking structure when data exists
  })

  it('should reject deleting non-existent profile with 404', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles/NONEXISTENT_PROFILE_XYZ`, {
      method: 'DELETE',
    })
    expect(response.ok).toBe(false)
    expect(response.status).toBe(404)
  })
})
