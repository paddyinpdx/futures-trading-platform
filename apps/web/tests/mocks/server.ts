import { setupServer } from 'msw/node'
import { errorHandlers } from './error-handlers'

// MSW server for error state testing only
// Normal API calls bypass MSW and hit the real test backend
export const server = setupServer(...errorHandlers)
