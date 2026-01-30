import { expect, test } from '@playwright/test'

/**
 * Smoke tests - verify critical paths work
 * These tests require both the frontend (5173) and test backend (8100) running
 */

test.describe('Smoke Tests', () => {
  test('app loads and displays header', async ({ page }) => {
    await page.goto('/')

    // Wait for app to hydrate
    await page.waitForLoadState('networkidle')

    // Check that the app rendered (look for nav or header elements)
    const header = page.locator('header, nav, [role="banner"]').first()
    await expect(header).toBeVisible({ timeout: 10000 })
  })

  test('can navigate to main views', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')

    // Look for navigation links - these may vary based on your app structure
    // Adjust selectors based on your actual nav structure
    const navLinks = page.locator('nav a, aside a, [role="navigation"] a')
    const linkCount = await navLinks.count()

    // App should have at least some navigation links
    expect(linkCount).toBeGreaterThan(0)
  })

  test('displays system status', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')

    // Give it time to load status from API
    await page.waitForTimeout(2000)

    // Check page doesn't show critical error state
    const pageContent = await page.content()
    expect(pageContent).not.toContain('Failed to load')
  })
})

test.describe('Positions View', () => {
  test('loads positions page', async ({ page }) => {
    // Navigate directly to positions if it's a separate route
    // Or look for positions section on main page
    await page.goto('/')
    await page.waitForLoadState('networkidle')

    // Wait for content to load
    await page.waitForTimeout(2000)

    // Page should render without errors
    const pageContent = await page.content()
    expect(pageContent).not.toContain('Error:')
  })
})

test.describe('Alerts View', () => {
  test('loads alerts page', async ({ page }) => {
    await page.goto('/')
    await page.waitForLoadState('networkidle')

    // Try to navigate to alerts view
    const alertsLink = page.locator(
      'a[href*="alert"], a:has-text("Alerts"), button:has-text("Alerts")',
    ).first()

    if (await alertsLink.isVisible()) {
      await alertsLink.click()
      await page.waitForLoadState('networkidle')
    }

    // Page should not have unhandled errors
    const pageContent = await page.content()
    expect(pageContent).not.toContain('Unhandled Error')
  })
})
