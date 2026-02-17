/**
 * Cognito OAuth2 PKCE Authentication Service
 *
 * Handles the full OAuth2 Authorization Code flow with PKCE against
 * AWS Cognito Hosted UI. Tokens stored in localStorage.
 *
 * In dev mode (import.meta.env.DEV), all methods are no-ops.
 */

const COGNITO_DOMAIN = import.meta.env.VITE_COGNITO_DOMAIN as string | undefined
const COGNITO_CLIENT_ID = import.meta.env.VITE_COGNITO_CLIENT_ID as string | undefined
const COGNITO_REDIRECT_URI = import.meta.env.VITE_COGNITO_REDIRECT_URI as string | undefined

const STORAGE_KEYS = {
  accessToken: 'keryx_access_token',
  idToken: 'keryx_id_token',
  refreshToken: 'keryx_refresh_token',
  expiresAt: 'keryx_token_expires_at',
  codeVerifier: 'keryx_pkce_verifier',
} as const

/** Generate a random string for PKCE code verifier. */
function generateCodeVerifier(): string {
  const array = new Uint8Array(32)
  crypto.getRandomValues(array)
  return btoa(String.fromCharCode(...array))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '')
}

/** Derive SHA-256 code challenge from verifier. */
async function generateCodeChallenge(verifier: string): Promise<string> {
  const encoder = new TextEncoder()
  const data = encoder.encode(verifier)
  const hash = await crypto.subtle.digest('SHA-256', data)
  return btoa(String.fromCharCode(...new Uint8Array(hash)))
    .replace(/\+/g, '-')
    .replace(/\//g, '_')
    .replace(/=+$/, '')
}

/** Redirect to Cognito Hosted UI for login. */
export async function login(): Promise<void> {
  if (!COGNITO_DOMAIN || !COGNITO_CLIENT_ID || !COGNITO_REDIRECT_URI) return

  const verifier = generateCodeVerifier()
  localStorage.setItem(STORAGE_KEYS.codeVerifier, verifier)

  const challenge = await generateCodeChallenge(verifier)

  const params = new URLSearchParams({
    response_type: 'code',
    client_id: COGNITO_CLIENT_ID,
    redirect_uri: COGNITO_REDIRECT_URI,
    scope: 'openid',
    code_challenge_method: 'S256',
    code_challenge: challenge,
  })

  window.location.href = `${COGNITO_DOMAIN}/oauth2/authorize?${params}`
}

/** Exchange authorization code for tokens. */
export async function handleCallback(code: string): Promise<boolean> {
  if (!COGNITO_DOMAIN || !COGNITO_CLIENT_ID || !COGNITO_REDIRECT_URI) return false

  const verifier = localStorage.getItem(STORAGE_KEYS.codeVerifier)
  if (!verifier) return false

  const body = new URLSearchParams({
    grant_type: 'authorization_code',
    client_id: COGNITO_CLIENT_ID,
    redirect_uri: COGNITO_REDIRECT_URI,
    code,
    code_verifier: verifier,
  })

  const response = await fetch(`${COGNITO_DOMAIN}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
  })

  if (!response.ok) return false

  const tokens = await response.json()
  storeTokens(tokens)
  localStorage.removeItem(STORAGE_KEYS.codeVerifier)
  return true
}

/** Refresh the access token using the refresh token. */
export async function refreshSession(): Promise<boolean> {
  if (!COGNITO_DOMAIN || !COGNITO_CLIENT_ID) return false

  const refreshToken = localStorage.getItem(STORAGE_KEYS.refreshToken)
  if (!refreshToken) return false

  const body = new URLSearchParams({
    grant_type: 'refresh_token',
    client_id: COGNITO_CLIENT_ID,
    refresh_token: refreshToken,
  })

  const response = await fetch(`${COGNITO_DOMAIN}/oauth2/token`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
    body,
  })

  if (!response.ok) return false

  const tokens = await response.json()
  storeTokens(tokens)
  return true
}

/** Get current access token, refreshing if expired. Returns null if not authenticated. */
export async function getAccessToken(): Promise<string | null> {
  if (import.meta.env.DEV) return null

  const token = localStorage.getItem(STORAGE_KEYS.accessToken)
  const expiresAt = Number(localStorage.getItem(STORAGE_KEYS.expiresAt) || '0')

  if (!token) return null

  // Refresh if expiring within 5 minutes
  if (Date.now() > expiresAt - 5 * 60 * 1000) {
    const refreshed = await refreshSession()
    if (!refreshed) return null
    return localStorage.getItem(STORAGE_KEYS.accessToken)
  }

  return token
}

/** Clear all tokens and redirect to Cognito logout. */
export function logout(): void {
  clearTokens()

  if (COGNITO_DOMAIN && COGNITO_CLIENT_ID) {
    const params = new URLSearchParams({
      client_id: COGNITO_CLIENT_ID,
      logout_uri: window.location.origin,
    })
    window.location.href = `${COGNITO_DOMAIN}/logout?${params}`
  }
}

/** Check if valid tokens exist in storage. */
export function hasValidTokens(): boolean {
  if (import.meta.env.DEV) return true

  const token = localStorage.getItem(STORAGE_KEYS.accessToken)
  const expiresAt = Number(localStorage.getItem(STORAGE_KEYS.expiresAt) || '0')

  // Consider valid if token exists and hasn't expired (refresh handles near-expiry)
  return !!token && Date.now() < expiresAt
}

/** Check if auth is configured (Cognito env vars present). */
export function isAuthConfigured(): boolean {
  return !!COGNITO_DOMAIN && !!COGNITO_CLIENT_ID && !!COGNITO_REDIRECT_URI
}

function storeTokens(tokens: {
  access_token: string
  id_token?: string
  refresh_token?: string
  expires_in: number
}): void {
  localStorage.setItem(STORAGE_KEYS.accessToken, tokens.access_token)
  if (tokens.id_token) {
    localStorage.setItem(STORAGE_KEYS.idToken, tokens.id_token)
  }
  if (tokens.refresh_token) {
    localStorage.setItem(STORAGE_KEYS.refreshToken, tokens.refresh_token)
  }
  const expiresAt = Date.now() + tokens.expires_in * 1000
  localStorage.setItem(STORAGE_KEYS.expiresAt, String(expiresAt))
}

function clearTokens(): void {
  Object.values(STORAGE_KEYS).forEach((key) => localStorage.removeItem(key))
}
