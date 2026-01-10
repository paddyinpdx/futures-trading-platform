import { useState, useEffect, useCallback } from 'react'
import { api } from '@/api/client'
import type { TradingProfile, TradingProfileSettings, RestrictionCriterion, ExitSettings, ExitCondition, ProfileType, ActiveProfiles } from '@/api/types'
import { useSystemStore } from '@/stores/useSystemStore'
import { Card, CardContent, CardHeader, CardTitle, CardDescription } from '@/components/ui/card'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Copy, Trash2, Play, Settings2, ChevronDown, ChevronRight, Edit2, Plus, X } from 'lucide-react'
import { toast } from 'sonner'

export function TradingProfiles() {
  const [profiles, setProfiles] = useState<TradingProfile[]>([])
  const [activeProfiles, setActiveProfiles] = useState<ActiveProfiles>({ base: null, long: null, short: null })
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
      const [data, active] = await Promise.all([
        api.getTradingProfiles(),
        api.getAllActiveProfiles(),
      ])
      setProfiles(data.profiles)
      setActiveProfiles(active)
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

  const handleActivate = async (name: string, profileType: ProfileType) => {
    try {
      const profile = await api.activateProfileForType(name, profileType)
      // Update store with new active profile if it's the base type
      if (profileType === 'base') {
        const restrictions = profile.settings?.management?.restrictions || []
        setActiveProfile(profile.name, restrictions.length > 0)
      }
      await fetchProfiles()
    } catch (error) {
      console.error('Failed to activate profile:', error)
    }
  }

  // Check if profile is active for its type
  const isProfileActiveForType = (profile: TradingProfile): boolean => {
    const active = activeProfiles[profile.profile_type]
    return active?.name === profile.name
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

  // Profile type badge colors
  const profileTypeBadge = (type: ProfileType) => {
    const colors = {
      base: 'bg-blue-100 text-blue-700 border-blue-200',
      long: 'bg-green-100 text-green-700 border-green-200',
      short: 'bg-red-100 text-red-700 border-red-200',
    }
    return colors[type]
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

      {/* Active Profiles Panel */}
      <Card className="bg-gradient-to-r from-blue-50 to-green-50 dark:from-blue-950/20 dark:to-green-950/20">
        <CardHeader className="pb-2">
          <CardTitle className="text-sm font-medium text-muted-foreground">Active Profiles</CardTitle>
        </CardHeader>
        <CardContent className="pt-0">
          <div className="grid grid-cols-3 gap-4">
            <div className="flex items-center gap-2">
              <Badge className={`${profileTypeBadge('base')} border`}>Base</Badge>
              <span className="text-sm font-medium">{activeProfiles.base?.name || '—'}</span>
            </div>
            <div className="flex items-center gap-2">
              <Badge className={`${profileTypeBadge('long')} border`}>Long</Badge>
              <span className="text-sm font-medium">{activeProfiles.long?.name || '—'}</span>
            </div>
            <div className="flex items-center gap-2">
              <Badge className={`${profileTypeBadge('short')} border`}>Short</Badge>
              <span className="text-sm font-medium">{activeProfiles.short?.name || '—'}</span>
            </div>
          </div>
        </CardContent>
      </Card>

      <div className="grid gap-4">
        {profiles.map((profile) => {
          const isActive = isProfileActiveForType(profile)
          return (
          <Card
            key={profile.name}
            className={isActive ? 'border-green-500 border-2' : ''}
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
                  <Badge className={`${profileTypeBadge(profile.profile_type)} border text-xs`}>
                    {profile.profile_type.charAt(0).toUpperCase() + profile.profile_type.slice(1)}
                  </Badge>
                  {isActive && (
                    <Badge className="bg-green-600">Active</Badge>
                  )}
                  {profile.is_system && (
                    <Badge variant="secondary">System</Badge>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  {!isActive && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => handleActivate(profile.name, profile.profile_type)}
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
                  {profile.name.toUpperCase() !== 'DEFAULT' && !isActive && (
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
          )
        })}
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

// Helper to format exit condition for display
function formatExitCondition(condition: ExitCondition): string {
  const parts: string[] = []
  if (condition.zone_type) {
    // Zone-based trigger
    const entryPts = condition.zone_entry_points || 0
    parts.push(`${condition.watch_ticker} ${entryPts}pts into ${condition.zone_type}`)
  } else if (condition.static_price !== undefined) {
    parts.push(`${condition.watch_ticker} @ ${condition.static_price}`)
  } else if (condition.points_from_entry !== undefined) {
    const sign = condition.points_from_entry >= 0 ? '+' : ''
    parts.push(`${condition.watch_ticker} ${sign}${condition.points_from_entry} pts from entry`)
  } else if (condition.level_name) {
    // Level with optional offset
    if (condition.level_offset && condition.level_offset !== 0) {
      const dir = condition.level_offset > 0 ? 'above' : 'below'
      parts.push(`${condition.watch_ticker} ${Math.abs(condition.level_offset)}pts ${dir} ${condition.level_name}`)
    } else {
      parts.push(`${condition.watch_ticker} @ ${condition.level_name}`)
    }
  }
  if (condition.zone_above || condition.zone_below) {
    parts.push(`zone: ${condition.zone_above || 0}/${condition.zone_below || 0}`)
  }
  if (condition.trigger_on === 'close') {
    parts.push('(close)')
  }
  return parts.length ? parts.join(' ') : 'not configured'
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
          {management.exit_settings && (
            <div className="mt-3 pt-3 border-t border-border/50">
              <div className="text-muted-foreground mb-2">Exit Settings</div>
              {management.exit_settings.take_profit && (
                <div className="text-xs text-green-600 font-mono">
                  TP: {formatExitCondition(management.exit_settings.take_profit)}
                </div>
              )}
              {management.exit_settings.stop_loss && (
                <div className="text-xs text-red-500 font-mono">
                  SL: {formatExitCondition(management.exit_settings.stop_loss)}
                </div>
              )}
              {management.exit_settings.breakeven_trigger && (
                <div className="text-xs text-amber-600 font-mono">
                  BE: {formatExitCondition(management.exit_settings.breakeven_trigger)}
                </div>
              )}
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
                  className="w-20 mt-1 px-3 py-2 border rounded-md bg-background"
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
            <div className="grid grid-cols-3 gap-4">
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
                  className="w-20 mt-1 px-3 py-2 border rounded-md bg-background"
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
                  className="w-16 mt-1 px-3 py-2 border rounded-md bg-background"
                  min={1}
                  max={10}
                />
              </div>
            </div>
          </div>

          {/* Exit Settings */}
          <ExitSettingsEditor
            exitSettings={settings.management.exit_settings}
            onChange={(newExitSettings) =>
              setSettings({
                ...settings,
                management: {
                  ...settings.management,
                  exit_settings: newExitSettings,
                },
              })
            }
          />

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

// Exit Settings Editor Component
interface ExitSettingsEditorProps {
  exitSettings?: ExitSettings
  onChange: (settings: ExitSettings | undefined) => void
}

function ExitSettingsEditor({ exitSettings, onChange }: ExitSettingsEditorProps) {
  const [expanded, setExpanded] = useState(false)

  const updateCondition = (
    type: 'take_profit' | 'stop_loss' | 'breakeven_trigger',
    condition: ExitCondition | undefined
  ) => {
    const newSettings = { ...exitSettings }
    if (condition) {
      newSettings[type] = condition
    } else {
      delete newSettings[type]
    }
    // If all conditions are removed, set to undefined
    if (!newSettings.take_profit && !newSettings.stop_loss && !newSettings.breakeven_trigger) {
      onChange(undefined)
    } else {
      onChange(newSettings)
    }
  }

  const hasAnyCondition = exitSettings?.take_profit || exitSettings?.stop_loss || exitSettings?.breakeven_trigger

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <button
          onClick={() => setExpanded(!expanded)}
          className="font-semibold flex items-center gap-2 text-blue-600 hover:text-blue-700"
        >
          {expanded ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
          Exit Settings
          {hasAnyCondition && <Badge variant="secondary" className="ml-2 text-xs">Configured</Badge>}
        </button>
      </div>

      {expanded && (
        <div className="space-y-4 pl-6 border-l-2 border-blue-200">
          <p className="text-sm text-muted-foreground">
            Define price-based exit conditions for take profit, stop loss, and breakeven triggers.
          </p>

          {/* Take Profit */}
          <ExitConditionEditor
            label="Take Profit"
            labelColor="text-green-600"
            condition={exitSettings?.take_profit}
            onChange={(c) => updateCondition('take_profit', c)}
          />

          {/* Stop Loss */}
          <ExitConditionEditor
            label="Stop Loss"
            labelColor="text-red-600"
            condition={exitSettings?.stop_loss}
            onChange={(c) => updateCondition('stop_loss', c)}
          />

          {/* Breakeven Trigger */}
          <ExitConditionEditor
            label="Breakeven Trigger"
            labelColor="text-amber-600"
            condition={exitSettings?.breakeven_trigger}
            onChange={(c) => updateCondition('breakeven_trigger', c)}
            isBreakeven
          />
        </div>
      )}
    </div>
  )
}

// Individual Exit Condition Editor
interface ExitConditionEditorProps {
  label: string
  labelColor: string
  condition?: ExitCondition
  onChange: (condition: ExitCondition | undefined) => void
  isBreakeven?: boolean
}

function ExitConditionEditor({ label, labelColor, condition, onChange, isBreakeven }: ExitConditionEditorProps) {
  const [enabled, setEnabled] = useState(!!condition)

  // Sync enabled state when condition prop changes externally
  useEffect(() => {
    setEnabled(!!condition)
  }, [condition])

  const handleToggle = (checked: boolean) => {
    setEnabled(checked)
    if (checked && !condition) {
      // Create default condition
      onChange({
        watch_ticker: 'SPX',
        points_from_entry: isBreakeven ? 10 : (label === 'Take Profit' ? 20 : -15),
      })
    } else if (!checked) {
      onChange(undefined)
    }
  }

  const updateField = <K extends keyof ExitCondition>(field: K, value: ExitCondition[K] | undefined) => {
    if (!condition) return
    const newCondition = { ...condition }
    if (value === undefined || value === '') {
      delete newCondition[field]
    } else {
      newCondition[field] = value
    }
    onChange(newCondition)
  }

  // Determine which target type is active
  const targetType = condition?.zone_type !== undefined
    ? 'zone'
    : condition?.static_price !== undefined
    ? 'static_price'
    : condition?.points_from_entry !== undefined
    ? 'points_from_entry'
    : condition?.level_name !== undefined
    ? 'level_name'
    : 'points_from_entry'

  const handleTargetTypeChange = (newType: string) => {
    if (!condition) return
    const newCondition: ExitCondition = { watch_ticker: condition.watch_ticker }
    // Preserve zone tolerance settings (not zone_type)
    if (condition.zone_above !== undefined) newCondition.zone_above = condition.zone_above
    if (condition.zone_below !== undefined) newCondition.zone_below = condition.zone_below
    if (condition.trigger_on) newCondition.trigger_on = condition.trigger_on

    switch (newType) {
      case 'static_price':
        newCondition.static_price = 6000
        break
      case 'points_from_entry':
        newCondition.points_from_entry = isBreakeven ? 10 : (label === 'Take Profit' ? 20 : -15)
        break
      case 'level_name':
        newCondition.level_name = 'prior_rth_low'
        break
      case 'zone':
        newCondition.zone_type = 'demand'
        newCondition.zone_entry_points = 5
        break
    }
    onChange(newCondition)
  }

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-3">
        <input
          type="checkbox"
          checked={enabled}
          onChange={(e) => handleToggle(e.target.checked)}
          className="h-4 w-4 rounded border-gray-300"
        />
        <span className={`font-medium ${labelColor}`}>{label}</span>
      </div>

      {enabled && condition && (
        <div className="ml-7 space-y-3 p-3 border rounded-md bg-card">
          {/* Watch Ticker */}
          <div className="flex items-center gap-2">
            <label className="text-sm text-muted-foreground w-24">Watch Ticker</label>
            <select
              value={condition.watch_ticker}
              onChange={(e) => updateField('watch_ticker', e.target.value)}
              className="px-2 py-1 border rounded bg-background text-sm"
            >
              <option value="SPX">SPX</option>
              <option value="MES1">MES1</option>
              <option value="MNQ1">MNQ1</option>
            </select>
          </div>

          {/* Target Type Selection */}
          <div className="flex items-center gap-2">
            <label className="text-sm text-muted-foreground w-24">Target Type</label>
            <select
              value={targetType}
              onChange={(e) => handleTargetTypeChange(e.target.value)}
              className="px-2 py-1 border rounded bg-background text-sm"
            >
              <option value="points_from_entry">Points from Entry</option>
              <option value="static_price">Static Price</option>
              <option value="level_name">Level (EMA, VWAP, etc.)</option>
              <option value="zone">Zone (Demand/Supply)</option>
            </select>
          </div>

          {/* Target Value Input */}
          {targetType === 'static_price' && (
            <div className="flex items-center gap-2">
              <label className="text-sm text-muted-foreground w-24">Target Price</label>
              <input
                type="number"
                value={condition.static_price || 6000}
                onChange={(e) => updateField('static_price', parseFloat(e.target.value) || 6000)}
                className="w-28 px-2 py-1 border rounded bg-background text-sm"
                step="0.5"
              />
            </div>
          )}

          {targetType === 'points_from_entry' && (
            <div className="flex items-center gap-2">
              <label className="text-sm text-muted-foreground w-24">Points</label>
              <input
                type="number"
                value={condition.points_from_entry || 0}
                onChange={(e) => updateField('points_from_entry', parseFloat(e.target.value) || 0)}
                className="w-20 px-2 py-1 border rounded bg-background text-sm"
                step="0.5"
              />
              <span className="text-xs text-muted-foreground">
                {(condition.points_from_entry || 0) >= 0 ? '(above entry)' : '(below entry)'}
              </span>
            </div>
          )}

          {targetType === 'level_name' && (
            <>
              <div className="flex items-center gap-2">
                <label className="text-sm text-muted-foreground w-24">Level</label>
                <select
                  value={condition.level_name || 'prior_rth_low'}
                  onChange={(e) => updateField('level_name', e.target.value)}
                  className="px-2 py-1 border rounded bg-background text-sm"
                >
                  <optgroup label="Session Levels">
                    <option value="prior_rth_high">Prior RTH High</option>
                    <option value="prior_rth_low">Prior RTH Low</option>
                    <option value="prior_rth_close">Prior RTH Close</option>
                    <option value="prior_close">Prior Close</option>
                    <option value="prior_halfback">Prior Halfback</option>
                    <option value="settlement">Settlement</option>
                  </optgroup>
                  <optgroup label="Overnight">
                    <option value="on_high">Overnight High</option>
                    <option value="on_low">Overnight Low</option>
                  </optgroup>
                  <optgroup label="EMAs (Intraday)">
                    <option value="5m8EMA">5m 8 EMA</option>
                    <option value="5m21EMA">5m 21 EMA</option>
                  </optgroup>
                  <optgroup label="EMAs (Daily)">
                    <option value="D8EMA">Daily 8 EMA</option>
                    <option value="D21EMA">Daily 21 EMA</option>
                    <option value="D50EMA">Daily 50 EMA</option>
                    <option value="D200EMA">Daily 200 EMA</option>
                  </optgroup>
                  <optgroup label="SMAs">
                    <option value="1m200SMA">1m 200 SMA</option>
                    <option value="15m150SMA">15m 150 SMA</option>
                    <option value="15m800EMA">15m 800 EMA</option>
                  </optgroup>
                  <optgroup label="VWAPs">
                    <option value="dvw_2d">2-Day VWAP</option>
                    <option value="rvw_d">Rolling Daily VWAP</option>
                    <option value="rvw_w">Rolling Weekly VWAP</option>
                    <option value="rvw_m">Rolling Monthly VWAP</option>
                    <option value="rvw_q">Rolling Quarterly VWAP</option>
                    <option value="rvw_y">Rolling Yearly VWAP</option>
                  </optgroup>
                  <optgroup label="Volume Profile">
                    <option value="poc">POC</option>
                    <option value="vah">VAH</option>
                    <option value="val">VAL</option>
                    <option value="vpoc1">VPOC 1</option>
                    <option value="vpoc2">VPOC 2</option>
                    <option value="vpoc3">VPOC 3</option>
                    <option value="vpoc4">VPOC 4</option>
                  </optgroup>
                  <optgroup label="Structural Points">
                    <option value="top_sp1">Top SP 1</option>
                    <option value="top_sp2">Top SP 2</option>
                    <option value="top_sp3">Top SP 3</option>
                    <option value="bottom_sp1">Bottom SP 1</option>
                    <option value="bottom_sp2">Bottom SP 2</option>
                    <option value="bottom_sp3">Bottom SP 3</option>
                  </optgroup>
                  <optgroup label="Other">
                    <option value="gap_fill">Gap Fill</option>
                  </optgroup>
                </select>
              </div>
              <div className="flex items-center gap-2">
                <label className="text-sm text-muted-foreground w-24">Offset</label>
                <input
                  type="number"
                  value={condition.level_offset ?? 0}
                  onChange={(e) => {
                    const val = parseFloat(e.target.value)
                    if (isNaN(val)) return
                    updateField('level_offset', val === 0 ? undefined : val)
                  }}
                  className="w-20 px-2 py-1 border rounded bg-background text-sm"
                  step="0.5"
                />
                <span className="text-xs text-muted-foreground">
                  {(condition.level_offset || 0) > 0 ? 'pts above' : (condition.level_offset || 0) < 0 ? 'pts below' : 'at level'}
                </span>
              </div>
            </>
          )}

          {targetType === 'zone' && (
            <>
              <div className="flex items-center gap-2">
                <label className="text-sm text-muted-foreground w-24">Zone Type</label>
                <select
                  value={condition.zone_type || 'demand'}
                  onChange={(e) => updateField('zone_type', e.target.value as 'demand' | 'supply')}
                  className="px-2 py-1 border rounded bg-background text-sm"
                >
                  <option value="demand">Demand Zone</option>
                  <option value="supply">Supply Zone</option>
                </select>
              </div>
              <div className="flex items-center gap-2">
                <label className="text-sm text-muted-foreground w-24">Entry Points</label>
                <input
                  type="number"
                  value={condition.zone_entry_points ?? 5}
                  onChange={(e) => updateField('zone_entry_points', parseFloat(e.target.value) || 0)}
                  className="w-20 px-2 py-1 border rounded bg-background text-sm"
                  step="0.5"
                  min="0"
                />
                <span className="text-xs text-muted-foreground">pts into zone</span>
              </div>
            </>
          )}

          {/* Zone Tolerance - only for static_price and level_name (not for points_from_entry, zone, or breakeven) */}
          {!isBreakeven && (targetType === 'static_price' || targetType === 'level_name') && (
            <div className="flex items-center gap-2">
              <label className="text-sm text-muted-foreground w-24">Tolerance</label>
              <input
                type="number"
                value={condition.zone_above ?? ''}
                onChange={(e) => updateField('zone_above', e.target.value ? parseFloat(e.target.value) : undefined)}
                className="w-16 px-2 py-1 border rounded bg-background text-sm"
                min="0"
                step="0.5"
              />
              <span className="text-xs text-muted-foreground">/</span>
              <input
                type="number"
                value={condition.zone_below ?? ''}
                onChange={(e) => updateField('zone_below', e.target.value ? parseFloat(e.target.value) : undefined)}
                className="w-16 px-2 py-1 border rounded bg-background text-sm"
                min="0"
                step="0.5"
              />
              <span className="text-xs text-muted-foreground">pts above/below target</span>
            </div>
          )}

          {/* Invalidation Zone - skip condition if entry is too close to target */}
          {!isBreakeven && (targetType === 'static_price' || targetType === 'level_name') && (
            <div className="flex items-center gap-2 pt-2 border-t border-border/50">
              <label className="text-sm text-muted-foreground w-24">Invalidate</label>
              <input
                type="number"
                value={condition.invalidate_zone_above ?? ''}
                onChange={(e) => updateField('invalidate_zone_above', e.target.value ? parseFloat(e.target.value) : undefined)}
                className="w-16 px-2 py-1 border rounded bg-background text-sm"
                min="0"
                step="0.5"
              />
              <span className="text-xs text-muted-foreground">/</span>
              <input
                type="number"
                value={condition.invalidate_zone_below ?? ''}
                onChange={(e) => updateField('invalidate_zone_below', e.target.value ? parseFloat(e.target.value) : undefined)}
                className="w-16 px-2 py-1 border rounded bg-background text-sm"
                min="0"
                step="0.5"
              />
              <span className="text-xs text-muted-foreground">skip if entry within pts</span>
            </div>
          )}
        </div>
      )}
    </div>
  )
}
