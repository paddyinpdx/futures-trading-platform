import { Card, CardContent } from '@/components/ui/card'

export function ScenariosTab() {
  return (
    <div className='space-y-4'>
      <h3 className='text-lg font-semibold'>Scenario Alert Configuration</h3>
      <Card>
        <CardContent className='space-y-4 pt-4 text-sm text-muted-foreground'>
          <div className='space-y-1'>
            <span className='text-base font-semibold text-foreground'>
              📉 Prior-RTH Failed Breakout
            </span>
            <p>
              Price pushes beyond yesterday's regular-session (RTH) high or low — often on a
              pre-market data-release run-up — but can't hold there and falls back through the level
              before mid-morning. That failed push traps the breakout crowd: a failed{' '}
              <strong>high</strong> is a bull-trap (short it); a failed <strong>low</strong>{' '}
              is a bear-trap (long it). The advisory fires at the <strong>reclaim</strong>{' '}
              — the 5-minute close back through the level — the actionable reversal moment, not the
              initial poke.
            </p>
          </div>

          <div className='space-y-1'>
            <span className='font-semibold text-foreground'>
              What it looks for (all within 06:30–08:55 PT)
            </span>
            <ol className='list-decimal space-y-1 pl-5'>
              <li>
                <strong>Take-out</strong>{' '}
                — a 5m bar pokes beyond the prior RTH level (a wick is enough; catches both a pure
                sweep and a close-beyond-then-fail).
              </li>
              <li>
                <strong>Run-in</strong>{' '}
                — the move into that poke was real: ≥25 pts on MES / ≥100 pts on MNQ, measured from
                the session extreme back through the pre-market run (from 05:30 PT).
              </li>
              <li>
                <strong>Hold</strong> — at least one 5m bar sat beyond the level.
              </li>
              <li>
                <strong>Reclaim</strong>{' '}
                — price closes back through to the correct side of the level before the 09:00 split.
                That reclaim bar is the trigger.
              </li>
            </ol>
          </div>

          <p>
            <strong className='text-foreground'>Timing model:</strong>{' '}
            the whole take-out → hold → reclaim must complete before the 09:00 split — the window
            encodes the assumption that these traps form in the morning (widened from 08:00 to 09:00
            to catch late-forming traps).
          </p>

          <p>
            <strong className='text-foreground'>Fixed behavior:</strong> watches{' '}
            <strong>both MES and MNQ</strong> and <strong>both</strong>{' '}
            the prior RTH high and low. Fires once per distinct formation per session, with a
            30-minute cooldown per ticker. Reconstructs earlier bars on startup, so a trap that
            formed before the app was watching is still caught.
          </p>
        </CardContent>
      </Card>
    </div>
  )
}
