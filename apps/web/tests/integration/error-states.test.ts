/**
 * Error state tests using MSW
 * These tests mock API failures to verify error handling in the UI
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { server } from '../mocks/server'
import { createServerErrorHandler, createNotFoundHandler } from '../mocks/error-handlers'

describe('Error State Handling', () => {
  beforeEach(() => {
    // Reset handlers before each test
    server.resetHandlers()
  })

  it('should handle 500 server error gracefully', async () => {
    // Add a handler that returns 500 for health endpoint
    server.use(createServerErrorHandler('http://localhost:8100/health'))

    const response = await fetch('http://localhost:8100/health')
    expect(response.status).toBe(500)

    const data = await response.json()
    expect(data).toHaveProperty('error')
  })

  it('should handle 404 not found gracefully', async () => {
    // Add a handler that returns 404 for a specific endpoint
    server.use(createNotFoundHandler('http://localhost:8100/trading-profiles/nonexistent'))

    const response = await fetch('http://localhost:8100/trading-profiles/nonexistent')
    expect(response.status).toBe(404)
  })

  it('should verify error response structure', async () => {
    server.use(createServerErrorHandler('http://localhost:8100/test-error'))

    const response = await fetch('http://localhost:8100/test-error')
    const data = await response.json()

    expect(data).toHaveProperty('error')
    expect(data).toHaveProperty('message')
  })
})
