import { useEffect, useState } from 'react'
import { api } from '@/api/client'

export function TunnelStatusBanner() {
  const [showBanner, setShowBanner] = useState(false)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const checkStatus = async () => {
      try {
        const data = await api.getStatus()
        const tunnel = data.tunnel

        if (!tunnel || !tunnel.configured) {
          // Tunnel URL not configured - don't show banner
          setShowBanner(false)
        } else if (!tunnel.healthy) {
          setShowBanner(true)
          setError(tunnel.error || 'Tunnel unreachable')
        } else {
          setShowBanner(false)
          setError(null)
        }
      } catch (err) {
        // API itself is down - don't show tunnel banner
        // (other indicators will show API is down)
        setShowBanner(false)
      }
    }

    // Check immediately
    checkStatus()

    // Check every 30 seconds
    const interval = setInterval(checkStatus, 30000)

    return () => clearInterval(interval)
  }, [])

  if (!showBanner) return null

  return (
    <div className="bg-red-600 text-white px-6 py-3 flex items-center justify-between shadow-lg border-b-2 border-red-700">
      <div className="flex items-center gap-3">
        <span className="text-2xl">🚇</span>
        <div>
          <div className="font-bold text-lg">Cloudflare Tunnel Down</div>
          <div className="text-sm text-red-100">
            TradingView alerts cannot reach this server. {error && `(${error})`}
          </div>
        </div>
      </div>
      <div className="text-sm text-red-200">
        Run: <code className="bg-red-700 px-2 py-1 rounded">docker-compose up -d cloudflared</code>
      </div>
    </div>
  )
}
