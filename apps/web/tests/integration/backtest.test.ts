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
      const defaultProfile = data.profiles.find((p: any) => p.name === 'DEFAULT')
      expect(defaultProfile).toBeDefined()
      expect(defaultProfile.is_system).toBe(true)

      // Should have BACKTEST profile
      const backtestProfile = data.profiles.find((p: any) => p.name === 'BACKTEST')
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
        save_run: false
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Should have backtest result structure
      expect(data).toHaveProperty('alerts_processed')
      expect(data).toHaveProperty('total_trades')
      expect(data).toHaveProperty('wins')
      expect(data).toHaveProperty('losses')
      expect(data).toHaveProperty('win_rate')
      expect(data).toHaveProperty('total_pnl_dollars')
    })

    it('should run date range backtest (start != end)', async () => {
      const requestBody = {
        date_range: {
          start: '2026-01-08',
          end: '2026-01-09'
        },
        profile_name: 'DEFAULT',
        save_run: false
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Should have daily_results for multi-day backtests
      expect(data).toHaveProperty('daily_results')
      expect(Array.isArray(data.daily_results)).toBe(true)
    })

    it('should run backtest with BACKTEST profile', async () => {
      const requestBody = {
        date: '2026-01-09',
        profile_name: 'BACKTEST',
        save_run: false
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      expect(data).toHaveProperty('alerts_processed')
      expect(data).toHaveProperty('total_trades')
    })

    it('should include core metrics in results', async () => {
      const requestBody = {
        date: '2026-01-09',
        profile_name: 'DEFAULT',
        save_run: false
      }

      const response = await fetch(`${TEST_API_BASE}/backtest`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(requestBody)
      })
      expect(response.ok).toBe(true)

      const data = await response.json()
      // Check core metrics are present
      expect(data).toHaveProperty('total_trades')
      expect(data).toHaveProperty('wins')
      expect(data).toHaveProperty('losses')
      expect(data).toHaveProperty('total_pnl_dollars')
      expect(data).toHaveProperty('alerts_processed')
    })

    it('should use DEFAULT profile when profile_name not provided', async () => {
      const requestBody = {
        date: '2026-01-09',
        save_run: false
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
        save_run: false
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
        save_run: false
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
