/* eslint-disable react-refresh/only-export-components */
import { render, type RenderOptions } from '@testing-library/react'
import type { ReactElement, ReactNode } from 'react'
import { BrowserRouter } from 'react-router-dom'

// Test API URL - must match docker-compose.test.yml
export const TEST_API_BASE = 'http://localhost:8100'

// Custom render that wraps components with providers
interface WrapperProps {
  children: ReactNode
}

function AllProviders({ children }: WrapperProps) {
  return <BrowserRouter>{children}</BrowserRouter>
}

function customRender(ui: ReactElement, options?: Omit<RenderOptions, 'wrapper'>) {
  return render(ui, { wrapper: AllProviders, ...options })
}

// Re-export everything from testing-library
export * from '@testing-library/react'
export { default as userEvent } from '@testing-library/user-event'

// Override render with custom render
export { customRender as render }

// Helper to wait for API responses in tests
export async function waitForApi(ms = 100): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, ms))
}

// Helper to check if test backend is available
export async function checkTestBackend(): Promise<boolean> {
  try {
    const response = await fetch(`${TEST_API_BASE}/health`)
    return response.ok
  } catch {
    return false
  }
}

// Cached backend availability (resolved once, shared across all test files)
let _backendAvailable: boolean | null = null
async function isBackendAvailable(): Promise<boolean> {
  if (_backendAvailable === null) {
    _backendAvailable = await checkTestBackend()
  }
  return _backendAvailable
}

/**
 * Wrapper for integration test suites that require the test backend.
 * Skips all tests in the suite if the backend is not available,
 * instead of throwing errors.
 */
export function describeIntegration(name: string, fn: () => void) {
  describe(name, () => {
    let available = false
    beforeAll(async () => {
      available = await isBackendAvailable()
    })
    beforeEach((ctx) => {
      if (!available) ctx.skip()
    })
    fn()
  })
}
