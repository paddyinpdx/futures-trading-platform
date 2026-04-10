import { stopDistance } from '@/utils/stopDistance'
import { describe, expect, it } from 'vitest'

describe('stopDistance', () => {
  describe('long', () => {
    it('shows negative when stop is below entry (risk)', () => {
      const result = stopDistance('long', 25187.25, 25137.25)
      expect(result.value).toBe(-50)
      expect(result.label).toBe('-50.0 pts')
      expect(result.protecting).toBe(false)
    })

    it('shows positive when stop is above entry (protecting)', () => {
      const result = stopDistance('long', 25187.25, 25216.00)
      expect(result.value).toBe(28.75)
      expect(result.label).toBe('+28.8 pts')
      expect(result.protecting).toBe(true)
    })

    it('shows +0.0 when stop equals entry', () => {
      const result = stopDistance('long', 25000, 25000)
      expect(result.value).toBe(0)
      expect(result.label).toBe('+0.0 pts')
      expect(result.protecting).toBe(true)
    })
  })

  describe('short', () => {
    it('shows negative when stop is above entry (risk)', () => {
      const result = stopDistance('short', 25000, 25050)
      expect(result.value).toBe(-50)
      expect(result.label).toBe('-50.0 pts')
      expect(result.protecting).toBe(false)
    })

    it('shows positive when stop is below entry (protecting)', () => {
      const result = stopDistance('short', 25000, 24997.75)
      expect(result.value).toBe(2.25)
      expect(result.label).toBe('+2.3 pts')
      expect(result.protecting).toBe(true)
    })

    it('shows +0.0 when stop equals entry', () => {
      const result = stopDistance('short', 25000, 25000)
      expect(result.value).toBe(0)
      expect(result.label).toBe('+0.0 pts')
      expect(result.protecting).toBe(true)
    })
  })
})
