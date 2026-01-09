import { useState, useEffect, useCallback } from 'react'
import { api } from '@/api/client'
import type { TradingProfile, TradingProfileSettings, RestrictionCriterion } from '@/api/types'
import { useSystemStore } from '@/stores/useSystemStore'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Copy, Trash2, Play, Settings2, ChevronDown, ChevronRight, Edit2, Plus, X } from 'lucide-react'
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
  const [editDialogOpen, setEditDialogOpen] = useState(false)
  const [editingProfile, setEditingProfile] = useState<TradingProfile | null>(null)
  const setActiveProfile = useSystemStore((s) => s.setActiveProfile)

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
      const profile = await api.activateTradingProfile(name)
      // Update store with new active profile
      const restrictions = profile.settings?.management?.restrictions || []
      setActiveProfile(profile.name, restrictions.length > 0)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to activate profile:', error)
    }
  }

  const openEditDialog = (profile: TradingProfile) => {
    setEditingProfile(profile)
    setEditDialogOpen(true)
  }

  const handleEditSave = async (updatedSettings: TradingProfileSettings) => {
    if (!editingProfile) return

    try {
      const updated = await api.updateTradingProfile(editingProfile.name, {
        settings: updatedSettings,
        description: editingProfile.description || undefined,
      })
      // If this is the active profile, update the store
      if (updated.is_active) {
        const restrictions = updated.settings?.management?.restrictions || []
        setActiveProfile(updated.name, restrictions.length > 0)
      }
      setEditDialogOpen(false)
      setEditingProfile(null)
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to update profile:', error)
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
                    onClick={() => openEditDialog(profile)}
                  >
                    <Edit2 size={14} className="mr-1" />
                    Edit
                  </Button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => openDuplicateDialog(profile.name)}
                  >
                    <Copy size={14} className="mr-1" />
                    Duplicate
                  </Button>
                  {profile.name.toUpperCase() !== 'DEFAULT' && !profile.is_active && (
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

      {/* Edit Dialog */}
      {editingProfile && (
        <ProfileEditDialog
          open={editDialogOpen}
          onOpenChange={setEditDialogOpen}
          profile={editingProfile}
          onSave={handleEditSave}
        />
      )}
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
          {management.restrictions && management.restrictions.length > 0 && (
            <div className="mt-3 pt-3 border-t border-border/50">
              <div className="text-muted-foreground mb-2">Auto-Trade Restrictions</div>
              {management.restrictions.map((r) => (
                <div key={r.id} className="text-xs text-red-500 font-mono">
                  {r.type === 'price'
                    ? `${r.ticker} must be ${r.operator} ${r.value}`
                    : `Time must be ${r.operator} ${r.value} PT`}
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  )
}

// Edit Dialog Component
interface ProfileEditDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  profile: TradingProfile
  onSave: (settings: TradingProfileSettings) => void
}

function ProfileEditDialog({ open, onOpenChange, profile, onSave }: ProfileEditDialogProps) {
  const [settings, setSettings] = useState<TradingProfileSettings>(profile.settings)
  const [restrictions, setRestrictions] = useState<RestrictionCriterion[]>(
    profile.settings.management?.restrictions || []
  )

  // Reset state when profile changes
  useEffect(() => {
    setSettings(profile.settings)
    setRestrictions(profile.settings.management?.restrictions || [])
  }, [profile])

  const handleSave = () => {
    onSave({
      ...settings,
      management: {
        ...settings.management,
        restrictions,
      },
    })
  }

  const addRestriction = () => {
    const newRestriction: RestrictionCriterion = {
      id: crypto.randomUUID(),
      type: 'price',
      operator: 'above',
      ticker: 'SPX',
      value: 6000,
    }
    setRestrictions([...restrictions, newRestriction])
  }

  const removeRestriction = (id: string) => {
    setRestrictions(restrictions.filter((r) => r.id !== id))
  }

  const updateRestriction = (id: string, updates: Partial<RestrictionCriterion>) => {
    setRestrictions(
      restrictions.map((r) => (r.id === id ? { ...r, ...updates } : r))
    )
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-w-2xl max-h-[80vh] overflow-y-auto">
        <DialogHeader>
          <DialogTitle>Edit Profile: {profile.name}</DialogTitle>
          <DialogDescription>
            Modify qualification and management settings for this profile
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-6 py-4">
          {/* Qualification Settings */}
          <div className="space-y-4">
            <h4 className="font-semibold flex items-center gap-2">
              <Settings2 size={16} />
              Qualification Settings
            </h4>
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="text-sm text-muted-foreground">Min Confidence</label>
                <input
                  type="number"
                  value={settings.qualification.min_confidence}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      qualification: {
                        ...settings.qualification,
                        min_confidence: parseInt(e.target.value) || 0,
                      },
                    })
                  }
                  className="w-full mt-1 px-3 py-2 border rounded-md bg-background"
                  min={0}
                  max={100}
                />
              </div>
            </div>
          </div>

          {/* Management Settings */}
          <div className="space-y-4">
            <h4 className="font-semibold flex items-center gap-2">
              <Settings2 size={16} />
              Management Settings
            </h4>
            <div className="grid grid-cols-2 gap-4">
              <div>
                <label className="text-sm text-muted-foreground">Stop Loss %</label>
                <input
                  type="number"
                  value={settings.management.stop_loss_pct}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      management: {
                        ...settings.management,
                        stop_loss_pct: parseInt(e.target.value) || 30,
                      },
                    })
                  }
                  className="w-full mt-1 px-3 py-2 border rounded-md bg-background"
                  min={1}
                  max={100}
                />
              </div>
              <div>
                <label className="text-sm text-muted-foreground">Max Open Trades</label>
                <input
                  type="number"
                  value={settings.management.max_open_trades || 3}
                  onChange={(e) =>
                    setSettings({
                      ...settings,
                      management: {
                        ...settings.management,
                        max_open_trades: parseInt(e.target.value) || 3,
                      },
                    })
                  }
                  className="w-full mt-1 px-3 py-2 border rounded-md bg-background"
                  min={1}
                  max={10}
                />
              </div>
            </div>
          </div>

          {/* Auto-Trade Restrictions */}
          <div className="space-y-4">
            <div className="flex items-center justify-between">
              <h4 className="font-semibold text-red-500">Auto-Trade Restrictions</h4>
              <Button size="sm" variant="outline" onClick={addRestriction}>
                <Plus size={14} className="mr-1" />
                Add Restriction
              </Button>
            </div>
            <p className="text-sm text-muted-foreground">
              When any restriction condition is NOT met, trades will require manual approval instead of auto-executing.
            </p>
            {restrictions.length === 0 ? (
              <div className="text-sm text-muted-foreground italic">
                No restrictions configured. All qualified trades will auto-execute.
              </div>
            ) : (
              <div className="space-y-3">
                {restrictions.map((r) => (
                  <RestrictionRow
                    key={r.id}
                    restriction={r}
                    onUpdate={(updates) => updateRestriction(r.id, updates)}
                    onRemove={() => removeRestriction(r.id)}
                  />
                ))}
              </div>
            )}
          </div>
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={handleSave}>Save Changes</Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

// Individual restriction row
function RestrictionRow({
  restriction,
  onUpdate,
  onRemove,
}: {
  restriction: RestrictionCriterion
  onUpdate: (updates: Partial<RestrictionCriterion>) => void
  onRemove: () => void
}) {
  return (
    <div className="flex items-center gap-2 p-3 border rounded-md bg-card">
      <select
        value={restriction.type}
        onChange={(e) => {
          const type = e.target.value as 'price' | 'time'
          onUpdate({
            type,
            operator: type === 'price' ? 'above' : 'after',
            ticker: type === 'price' ? 'SPX' : undefined,
            value: type === 'price' ? 6000 : '09:00',
          })
        }}
        className="px-2 py-1 border rounded bg-background text-sm"
      >
        <option value="price">Price</option>
        <option value="time">Time</option>
      </select>

      {restriction.type === 'price' ? (
        <>
          <select
            value={restriction.ticker || 'SPX'}
            onChange={(e) => onUpdate({ ticker: e.target.value })}
            className="px-2 py-1 border rounded bg-background text-sm"
          >
            <option value="SPX">SPX</option>
            <option value="MES1">MES1</option>
            <option value="MNQ1">MNQ1</option>
          </select>
          <select
            value={restriction.operator}
            onChange={(e) => onUpdate({ operator: e.target.value as 'above' | 'below' })}
            className="px-2 py-1 border rounded bg-background text-sm"
          >
            <option value="above">above</option>
            <option value="below">below</option>
          </select>
          <input
            type="number"
            value={typeof restriction.value === 'number' ? restriction.value : 6000}
            onChange={(e) => onUpdate({ value: parseFloat(e.target.value) || 0 })}
            className="w-24 px-2 py-1 border rounded bg-background text-sm"
          />
        </>
      ) : (
        <>
          <span className="text-sm text-muted-foreground">Time must be</span>
          <select
            value={restriction.operator}
            onChange={(e) => onUpdate({ operator: e.target.value as 'after' | 'before' })}
            className="px-2 py-1 border rounded bg-background text-sm"
          >
            <option value="after">after</option>
            <option value="before">before</option>
          </select>
          <input
            type="time"
            value={typeof restriction.value === 'string' ? restriction.value : '09:00'}
            onChange={(e) => onUpdate({ value: e.target.value })}
            className="px-2 py-1 border rounded bg-background text-sm"
          />
          <span className="text-sm text-muted-foreground">PT</span>
        </>
      )}

      <Button
        size="sm"
        variant="ghost"
        onClick={onRemove}
        className="ml-auto text-red-500 hover:text-red-600 hover:bg-red-50"
      >
        <X size={16} />
      </Button>
    </div>
  )
}
