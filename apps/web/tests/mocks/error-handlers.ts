import { http, HttpResponse } from 'msw'

// These handlers are used ONLY for testing error states
// They are not active by default - tests must explicitly enable them
// Normal API calls bypass MSW and hit the real test backend

export const errorHandlers = [
  // Empty by default - handlers added per-test as needed
]

// Error handler factories for use in specific tests
export const createServerErrorHandler = (path: string) =>
  http.get(path, () => {
    return HttpResponse.json(
      { error: 'Internal Server Error', message: 'Something went wrong' },
      { status: 500 },
    )
  })

export const createNetworkErrorHandler = (path: string) =>
  http.get(path, () => {
    return HttpResponse.error()
  })

export const createNotFoundHandler = (path: string) =>
  http.get(path, () => {
    return HttpResponse.json(
      { error: 'Not Found', message: 'Resource not found' },
      { status: 404 },
    )
  })

export const createTimeoutHandler = (path: string, delayMs = 30000) =>
  http.get(path, async () => {
    await new Promise((resolve) => setTimeout(resolve, delayMs))
    return HttpResponse.json({ data: 'too late' })
  })
