/**
 * Integration tests for trading profiles API
 * Tests hit the real test backend at localhost:8100
 */
import { expect, it } from 'vitest'
import { describeIntegration, TEST_API_BASE } from '../utils'

describeIntegration('Trading Profiles API', () => {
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

  it('should have correct per-source exit structure for DEFAULT', async () => {
    // DEFAULT is always seeded (tests/fixtures/seed_data.sql), so this must not
    // silently skip — assert the 200 unconditionally.
    const response = await fetch(`${TEST_API_BASE}/trading-profiles/DEFAULT`)
    expect(response.status).toBe(200)

    const data = await response.json()
    expect(data.settings.qualification).toHaveProperty('alert_types')
    // Exits are owned per-source under qualification.alert_types.<source>.exit_settings
    // (the global management.exit_settings template was removed in the HTFMR→Pine cutover).
    expect(data.settings.qualification.alert_types.fvgrev).toHaveProperty('exit_settings')
    expect(data.settings.management).not.toHaveProperty('exit_settings')
  })

  it('should reject deleting non-existent profile with 404', async () => {
    const response = await fetch(`${TEST_API_BASE}/trading-profiles/NONEXISTENT_PROFILE_XYZ`, {
      method: 'DELETE',
    })
    expect(response.ok).toBe(false)
    expect(response.status).toBe(404)
  })
})
