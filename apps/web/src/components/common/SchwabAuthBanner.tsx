import { api } from '@/api/client'
import { Button } from '@/components/ui/button'
import { useEffect, useState } from 'react'

interface SchwabStatus {
  authenticated: boolean
  credentials_configured?: boolean
  expired?: boolean
  message?: string
}

export function SchwabAuthBanner() {
  const [showBanner, setShowBanner] = useState(false)
  const [status, setStatus] = useState<SchwabStatus | null>(null)

  useEffect(() => {
    const checkStatus = async () => {
      try {
        const data = await api.getSchwabStatus()
        setStatus(data)

        // Show banner if credentials not configured OR not authenticated OR token expired
        if (!data.credentials_configured || !data.authenticated || data.expired) {
          setShowBanner(true)
        } else {
          setShowBanner(false)
        }
      } catch (error) {
        console.error('Failed to check Schwab status:', error)
      }
    }

    // Check immediately
    checkStatus()

    // Check every 30 seconds
    const interval = setInterval(checkStatus, 30000)

    return () => clearInterval(interval)
  }, [])

  const handleReAuth = () => {
    if (!status?.credentials_configured) {
      alert(
        'Schwab API credentials are not configured.\n\nPlease set the following environment variables:\n- SCHWAB_CLIENT_ID\n- SCHWAB_CLIENT_SECRET\n- SCHWAB_CALLBACK_URL\n\nThen restart the service.',
      )
      return
    }

    // Open Schwab login in new window
    const loginUrl = api.getSchwabLoginUrl()
    const popup = window.open(loginUrl, '_blank', 'width=600,height=800')

    if (!popup) {
      alert('Popup blocked! Please allow popups for this site.')
      return
    }

    // Monitor popup and check status immediately when it closes
    const checkPopupClosed = setInterval(() => {
      if (popup.closed) {
        clearInterval(checkPopupClosed)

        // Check status immediately
        api.getSchwabStatus().then(data => {
          setStatus(data)
          if (data.authenticated && !data.expired) {
            setShowBanner(false)
          }
        }).catch(error => {
          console.error('Failed to check status after auth:', error)
        })
      }
    }, 500) // Check every 500ms if popup is closed
  }

  if (!showBanner) return null

  // Different message if credentials aren't configured vs token expired
  const title = !status?.credentials_configured
    ? 'Schwab API Not Configured'
    : 'Schwab Authentication Required'

  const buttonText = !status?.credentials_configured
    ? 'Setup Instructions'
    : 'Re-Authenticate Now'

  return (
    <div className='bg-red-600 text-white px-6 py-3 flex items-center justify-between shadow-lg border-b-2 border-red-700'>
      <div className='flex items-center gap-3'>
        <span className='text-2xl'>⚠️</span>
        <div>
          <div className='font-bold text-lg'>{title}</div>
          <div className='text-sm text-red-100'>
            {status?.message
              || 'Your Schwab API token is missing or expired. Trading is paused until you re-authenticate.'}
          </div>
        </div>
      </div>
      <Button
        onClick={handleReAuth}
        className='bg-white text-red-600 hover:bg-red-50 font-semibold whitespace-nowrap'
        size='lg'
      >
        {buttonText}
      </Button>
    </div>
  )
}
