import { useAnnouncementStore } from '@/stores/useAnnouncementStore'
import { configService, log } from './config'

class SchedulerService {
  private playedToday = new Set<number>()
  private intervalId: number | null = null
  private lastReloadDate: string | null = null

  start() {
    const config = configService.getConfig()
    if (!config) {
      log('Scheduler: Config not loaded yet')
      return
    }

    if (!config.announcements || config.announcements.length === 0) {
      log('Scheduler: No announcements scheduled.')
      return
    }

    log(
      `Scheduler: Loaded ${config.announcements.length} announcements, `
        + `${config.holidays.size} holidays, ${config.earlyClose.size} early close days, `
        + `${config.quietPeriods.length} quiet periods`,
    )

    // Log announcement details
    for (const item of config.announcements) {
      const days = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun']
      const dayStr = item.days.map((d) => days[d]).join(', ')
      const flags = []
      if (item.skipHolidays) flags.push('skip holidays')
      if (item.skipEarlyClose) flags.push('skip early close')
      if (item.earlyCloseOnly) flags.push('early close only')
      const flagStr = flags.length > 0 ? ` (${flags.join(', ')})` : ''
      const timeStr = `${String(item.time.hour).padStart(2, '0')}:${
        String(item.time.minute).padStart(2, '0')
      }`
      log(`  • ${timeStr} [${dayStr}]${flagStr} - ${item.message.substring(0, 30)}...`)
    }

    // Check every 30 seconds
    this.intervalId = window.setInterval(() => {
      this.checkAnnouncements()
    }, 30000)

    // Initial check
    this.checkAnnouncements()
  }

  private checkAnnouncements() {
    const config = configService.getConfig()
    if (!config) return

    const now = new Date()
    const currentDate = now.toISOString().split('T')[0]

    // Reset at midnight and reload config
    if (this.lastReloadDate !== currentDate) {
      this.playedToday.clear()
      configService.load().catch((error) => {
        console.error('Failed to reload config:', error)
      })
      log('Scheduler: Reloaded config for new day')
      this.lastReloadDate = currentDate
    }

    const currentHour = now.getHours()
    const currentMinute = now.getMinutes()

    // Check each scheduled item
    for (let i = 0; i < config.announcements.length; i++) {
      const item = config.announcements[i]

      if (
        currentHour === item.time.hour
        && currentMinute === item.time.minute
        && !this.playedToday.has(i)
      ) {
        if (configService.shouldAnnounce(item, now)) {
          log('🔔 Triggering scheduled announcement...')
          this.showAnnouncement(item.message)
        }

        this.playedToday.add(i)
      }
    }
  }

  private showAnnouncement(message: string) {
    log(`📢 Announcement: ${message}`)

    // Show announcement in header
    useAnnouncementStore.getState().setMessage(message)
  }

  stop() {
    if (this.intervalId !== null) {
      clearInterval(this.intervalId)
      this.intervalId = null
    }
  }
}

export const schedulerService = new SchedulerService()
