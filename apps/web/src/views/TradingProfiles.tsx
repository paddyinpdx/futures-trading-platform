import { useState, useEffect, useCallback } from 'react'
import { api } from '@/api/client'
import type { TradingProfile, TradingProfileSettings } from '@/api/types'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Copy, Trash2, Play, Settings2, ChevronDown, ChevronRight } from 'lucide-react'
import { toast } from 'sonner'

export function TradingProfiles() {
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [loading, setLoading] = useState(true)
  const [expandedProfile, setExpandedProfile] = useState<string | null>(null)
  const [duplicateDialogOpen, setDuplicateDialogOpen] = useState(false)
  const [duplicateSource, setDuplicateSource] = useState<string | null>(null)
  const [duplicateName, setDuplicateName] = useState('')
  const [deleteDialogOpen, setDeleteDialogOpen] = useState(false)
  const [deleteTarget, setDeleteTarget] = useState<string | null>(null)

  const fetchProfiles = useCallback(async () => {
    try {
      setLoading(true)
      const data = await api.getTradingProfiles()
      setProfiles(data.profiles)
    } catch (error) {
      console.error('Failed to fetch profiles:', error)
      toast.error('Failed to load trading profiles')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    fetchProfiles()
  }, [fetchProfiles])

  const handleActivate = async (name: string) => {
    try {
      await api.activateTradingProfile(name)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to activate profile:', error)
    }
  }

  const handleDuplicate = async () => {
    if (!duplicateSource || !duplicateName.trim()) return

    try {
      await api.duplicateTradingProfile(duplicateSource, { new_name: duplicateName.trim() })
      setDuplicateDialogOpen(false)
      setDuplicateName('')
      setDuplicateSource(null)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to duplicate profile:', error)
    }
  }

  const handleDelete = async () => {
    if (!deleteTarget) return

    try {
      await api.deleteTradingProfile(deleteTarget)
      setDeleteDialogOpen(false)
      setDeleteTarget(null)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to delete profile:', error)
    }
  }

  const openDuplicateDialog = (name: string) => {
    setDuplicateSource(name)
    setDuplicateName(`${name} (Copy)`)
    setDuplicateDialogOpen(true)
  }

  const openDeleteDialog = (name: string) => {
    setDeleteTarget(name)
    setDeleteDialogOpen(true)
  }

  const toggleExpand = (name: string) => {
    setExpandedProfile(expandedProfile === name ? null : name)
  }

  if (loading) {
    return (
      <div className="flex items-center justify-center h-64">
        <div className="text-muted-foreground">Loading profiles...</div>
      </div>
    )
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold">Trading Profiles</h2>
          <p className="text-muted-foreground">
            Manage your trading qualification and management settings
          </p>
        </div>
      </div>

      <div className="grid gap-4">
        {profiles.map((profile) => (
          <Card
            key={profile.name}
            className={profile.is_active ? 'border-green-500 border-2' : ''}
          >
            <CardHeader className="pb-2">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-3">
                  <button
                    onClick={() => toggleExpand(profile.name)}
                    className="text-muted-foreground hover:text-foreground"
                  >
                    {expandedProfile === profile.name ? (
                      <ChevronDown size={20} />
                    ) : (
                      <ChevronRight size={20} />
                    )}
                  </button>
                  <CardTitle className="text-lg">{profile.name}</CardTitle>
                  {profile.is_active && (
                    <Badge className="bg-green-600">Active</Badge>
                  )}
                  {profile.is_system && (
                    <Badge variant="secondary">System</Badge>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  {!profile.is_active && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => handleActivate(profile.name)}
                      className="text-green-600 border-green-600 hover:bg-green-50"
                    >
                      <Play size={14} className="mr-1" />
                      Activate
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => openDuplicateDialog(profile.name)}
                  >
                    <Copy size={14} className="mr-1" />
                    Duplicate
                  </Button>
                  {!profile.is_system && !profile.is_active && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => openDeleteDialog(profile.name)}
                      className="text-red-600 border-red-600 hover:bg-red-50"
                    >
                      <Trash2 size={14} />
                    </Button>
                  )}
                </div>
              </div>
              {profile.description && (
                <CardDescription className="ml-8">{profile.description}</CardDescription>
              )}
            </CardHeader>

            {expandedProfile === profile.name && (
              <CardContent className="pt-0">
                <ProfileSettingsSummary settings={profile.settings} />
              </CardContent>
            )}
          </Card>
        ))}
      </div>

      {/* Duplicate Dialog */}
      <Dialog open={duplicateDialogOpen} onOpenChange={setDuplicateDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Duplicate Profile</DialogTitle>
            <DialogDescription>
              Create a copy of "{duplicateSource}" with a new name
            </DialogDescription>
          </DialogHeader>
          <div className="py-4">
            <label className="text-sm font-medium">New Profile Name</label>
            <input
              type="text"
              value={duplicateName}
              onChange={(e) => setDuplicateName(e.target.value)}
              className="w-full mt-2 px-3 py-2 border rounded-md bg-background"
              placeholder="Enter profile name"
            />
          </div>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDuplicateDialogOpen(false)}>
              Cancel
            </Button>
            <Button onClick={handleDuplicate} disabled={!duplicateName.trim()}>
              Create Copy
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      {/* Delete Dialog */}
      <Dialog open={deleteDialogOpen} onOpenChange={setDeleteDialogOpen}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>Delete Profile</DialogTitle>
            <DialogDescription>
              Are you sure you want to delete "{deleteTarget}"? This action cannot be undone.
            </DialogDescription>
          </DialogHeader>
          <DialogFooter>
            <Button variant="outline" onClick={() => setDeleteDialogOpen(false)}>
              Cancel
            </Button>
            <Button variant="destructive" onClick={handleDelete}>
              Delete
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  )
}

// Summary component for profile settings
function ProfileSettingsSummary({ settings }: { settings: TradingProfileSettings }) {
  const { qualification, management } = settings

  return (
    <div className="grid grid-cols-2 gap-6 mt-4 ml-8">
      {/* Qualification Settings */}
      <div>
        <h4 className="font-semibold text-sm mb-3 flex items-center gap-2">
          <Settings2 size={16} />
          Qualification Settings
        </h4>
        <div className="space-y-2 text-sm">
          <div className="flex justify-between">
            <span className="text-muted-foreground">Min Confidence</span>
            <span className="font-mono">{qualification.min_confidence}</span>
          </div>
          {qualification.alert_types && (
            <div className="flex justify-between">
              <span className="text-muted-foreground">Alert Types</span>
              <span className="font-mono text-xs">
                {Object.entries(qualification.alert_types)
                  .filter(([_, enabled]) => enabled)
                  .map(([type]) => type)
                  .join(', ') || 'All'}
              </span>
            </div>
          )}
          {qualification.level_context && (
            <div className="flex justify-between">
              <span className="text-muted-foreground">Level Threshold</span>
              <span className="font-mono">{qualification.level_context.threshold || 5}pts</span>
            </div>
          )}
          {qualification.time_adjustments && (
            <>
              <div className="flex justify-between">
                <span className="text-muted-foreground">Early Session Adj</span>
                <span className="font-mono">{qualification.time_adjustments.early_session || 0}</span>
              </div>
              <div className="flex justify-between">
                <span className="text-muted-foreground">Lunch Session Adj</span>
                <span className="font-mono">{qualification.time_adjustments.lunch_session || 0}</span>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Management Settings */}
      <div>
        <h4 className="font-semibold text-sm mb-3 flex items-center gap-2">
          <Settings2 size={16} />
          Management Settings
        </h4>
        <div className="space-y-2 text-sm">
          <div className="flex justify-between">
            <span className="text-muted-foreground">Profit Target</span>
            <span className="font-mono">
              {management.profit_target_pct !== null && management.profit_target_pct !== undefined
                ? `${management.profit_target_pct}%`
                : 'Runner (no target)'}
            </span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted-foreground">Stop Loss</span>
            <span className="font-mono">{management.stop_loss_pct}%</span>
          </div>
          <div className="flex justify-between">
            <span className="text-muted-foreground">Max Open Trades</span>
            <span className="font-mono">{management.max_open_trades || 3}</span>
          </div>
          {management.breakeven && (
            <div className="flex justify-between">
              <span className="text-muted-foreground">Breakeven</span>
              <span className="font-mono">
                {management.breakeven.enabled
                  ? `@ ${management.breakeven.trigger_pct}%`
                  : 'Disabled'}
              </span>
            </div>
          )}
          {management.trailing && (
            <div className="flex justify-between">
              <span className="text-muted-foreground">Trailing Stop</span>
              <span className="font-mono">
                {management.trailing.enabled
                  ? `@ ${management.trailing.trigger_pct}%`
                  : 'Disabled'}
              </span>
            </div>
          )}
          {management.eod_risk_close && (
            <div className="flex justify-between">
              <span className="text-muted-foreground">EOD Risk Close</span>
              <span className="font-mono">
                {management.eod_risk_close.enabled
                  ? `${management.eod_risk_close.minutes_before_close}min before close`
                  : 'Disabled'}
              </span>
            </div>
          )}
        </div>
      </div>
    </div>
  )
}
