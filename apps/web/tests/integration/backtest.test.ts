/**
 * Integration tests for Backtester API and UI simplification
 * Tests verify the simplified date configuration and profile selection
 */
import { describe, it, expect, beforeAll } from 'vitest'
import { TEST_API_BASE, checkTestBackend } from '../utils'

describe('Backtester API', () => {
  beforeAll(async () => {
    const isAvailable = await checkTestBackend()
    if (!isAvailable) {
      throw new Error('Test backend not available. Start it with: docker-compose -f docker-compose.test.yml up -d')
    }
  })

  describe('Trading Profiles', () => {
    it('should return trading profiles including BACKTEST', async () => {
      const response = await fetch(`${TEST_API_BASE}/trading-profiles`)
      expect(response.ok).toBe(true)

      const data = await response.json()
      expect(data).toHaveProperty('profiles')
      expect(Array.isArray(data.profiles)).toBe(true)
      expect(data.profiles.length).toBeGreaterThan(0)

      // Should have DEFAULT profile
      const defaultProfile = data.profiles.find((p: { name: string }) => p.name === 'DEFAULT')
      expect(defaultProfile).toBeDefined()
      expect(defaultProfile.is_system).toBe(true)

      // Should have BACKTEST profile
      const backtestProfile = data.profiles.find((p: { name: string }) => p.name === 'BACKTEST')
      expect(backtestProfile).toBeDefined()
      expect(backtestProfile.is_system).toBe(false) // BACKTEST is user-modifiable
    })

    it('should have required settings in profiles', async () => {
      const response = await fetch(`${TEST_API_BASE}/trading-profiles`)
      const data = await response.json()

      for (const profile of data.profiles) {
        expect(profile).toHaveProperty('name')
        expect(profile).toHaveProperty('settings')

        // Check required settings structure
        expect(profile.settings).toHaveProperty('position')
        expect(profile.settings).toHaveProperty('qualification')
        expect(profile.settings).toHaveProperty('management')
      }
    })
  })

  describe('Data Availability (Check Availability)', () => {
    it('should check data availability for a profile and date', async () => {
      // Use a date that should have data in seed
      const response = await fetch(`${TEST_API_BASE}/backtest/check-availability?profile_name=DEFAULT&start_date=2026-01-09`)
      expect(response.ok).toBe(true)

      const data = await response.json()
      expect(data).toHaveProperty('profile_name')
      expect(data).toHaveProperty('start_date')
      expect(data).toHaveProperty('end_date')
      expect(data).toHaveProperty('can_proceed')
      expect(data).toHaveProperty('has_gaps')
      expect(data).toHaveProperty('summary')
      expect(data).toHaveProperty('requirements')

      // Requirements should be an array
      expect(Array.isArray(data.requirements)).toBe(true)
    })

    it('should require profile_name parameter', async () => {
      // Missing profile_name should return 422
      const response = await fetch(`${TEST_API_BASE}/backtest/check-availability?start_date=2026-01-09`)
      expect(response.status).toBe(422)
    })
  })

  describe('Backtest Execution', () => {
    it('should run single-day backtest (start == end)', async () => {
      const requestBody = {
        date: '2026-01-09', // Single date format
        profile_name: 'DEFAULT',
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Minimal response - stats come from /trades/stats endpoint
      expect(data).toHaveProperty('status')
      expect(['completed', 'failed', 'cancelled']).toContain(data.status)
    })

    it('should run date range backtest (start != end)', async () => {
      const requestBody = {
        date_range: {
          start: '2026-01-08',
          end: '2026-01-09'
        },
        profile_name: 'DEFAULT',
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Minimal response with date range info - stats come from /trades/stats
      expect(data).toHaveProperty('status')
      expect(data).toHaveProperty('date_range_start')
      expect(data).toHaveProperty('date_range_end')
    })

    it('should run backtest with BACKTEST profile', async () => {
      const requestBody = {
        date: '2026-01-09',
        profile_name: 'BACKTEST',
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Minimal response - stats come from /trades/stats endpoint
      expect(data).toHaveProperty('status')
    })

    it('should return minimal response with status', async () => {
      const requestBody = {
        date: '2026-01-09',
        profile_name: 'DEFAULT',
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Minimal response - stats fetched via /trades/stats endpoint
      expect(data).toHaveProperty('status')
      // Should NOT have inline stats
      expect(data).not.toHaveProperty('total_trades')
      expect(data).not.toHaveProperty('wins')
      expect(data).not.toHaveProperty('alerts_processed')
    })

    it('should use DEFAULT profile when profile_name not provided', async () => {
      const requestBody = {
        date: '2026-01-09',
        // No profile_name - should default to DEFAULT
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })

      // Should succeed with default profile
      expect(response.ok).toBe(true)
    })

    it('should reject backtest with invalid date format', async () => {
      const requestBody = {
        date: 'invalid-date',
        profile_name: 'DEFAULT',
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })

      // Should return 422 validation error
      expect(response.status).toBe(422)
    })

    it('should reject non-existent profile', async () => {
      const requestBody = {
        date: '2026-01-09',
        profile_name: 'NON_EXISTENT_PROFILE',
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })

      // API validates profile exists and returns 422 validation error
      expect(response.status).toBe(422)
    })
  })

  describe('Available Dates', () => {
    it('should return available dates', async () => {
      const response = await fetch(`${TEST_API_BASE}/backtest/available-dates?days=30`)
      expect(response.ok).toBe(true)

      const data = await response.json()
      // API returns available_dates, not dates
      expect(data).toHaveProperty('available_dates')
      expect(Array.isArray(data.available_dates)).toBe(true)
    })

    it('should return available dates with correct structure', async () => {
      const response = await fetch(`${TEST_API_BASE}/backtest/available-dates?days=30`)
      const data = await response.json()

      // Check structure if any dates exist
      if (data.available_dates && data.available_dates.length > 0) {
        const dateInfo = data.available_dates[0]
        expect(dateInfo).toHaveProperty('date')
        expect(dateInfo).toHaveProperty('price_snapshots')
      }
    })
  })

  describe('Backtest Runs (History)', () => {
    it('should return backtest runs list', async () => {
      const response = await fetch(`${TEST_API_BASE}/backtest/runs?limit=10`)
      expect(response.ok).toBe(true)

      const data = await response.json()
      expect(data).toHaveProperty('runs')
      expect(data).toHaveProperty('total')
      expect(Array.isArray(data.runs)).toBe(true)
    })
  })
})
