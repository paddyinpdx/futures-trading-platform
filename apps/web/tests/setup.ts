import '@testing-library/jest-dom/vitest'
import { cleanup } from '@testing-library/react'
import { afterAll, afterEach, beforeAll } from 'vitest'
import { server } from './mocks/server'

// Test backend URL - matches docker-compose.test.yml
export const TEST_API_URL = 'http://localhost:8100'

// Set up MSW for error state tests only
beforeAll(() => {
  // Start MSW server in bypass mode - only handles explicitly mocked routes
  server.listen({ onUnhandledRequest: 'bypass' })
})

afterEach(() => {
  // Clean up React components
  cleanup()
  // Reset any MSW handlers added during tests
  server.resetHandlers()
})

afterAll(() => {
  server.close()
})

// Global test utilities
export function getTestApiUrl(path: string): string {
  return `${TEST_API_URL}${path}`
}
