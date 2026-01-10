/* eslint-disable react-refresh/only-export-components */
import { render, type RenderOptions } from '@testing-library/react'
import { BrowserRouter } from 'react-router-dom'
import type { ReactElement, ReactNode } from 'react'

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
