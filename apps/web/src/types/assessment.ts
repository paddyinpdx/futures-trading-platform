export type Direction = 'long' | 'short'
export type FactorState = 'pos' | 'warn' | 'neg'
export type FactorGroup = 'setup' | 'timing' | 'agreement'
export type LeanVerdict = 'TAKE' | 'WAIT-FOR' | 'PASS'
export type Confidence = 'low' | 'medium' | 'high'
export type OverlayProvenance = 'live' | 'reconstructed' | 'unavailable'

export interface AssessmentFactor {
  group: FactorGroup
  key: string
  label: string
  state: FactorState
  verdict: string
  detail: string
}

export interface Lean {
  verdict: LeanVerdict
  confidence: Confidence
  rationale: string
}

export interface InstrumentAssessment {
  ticker: string
  direction: Direction
  spot: number | null
  lean: Lean
  factors: AssessmentFactor[]
}

export interface HistoricalCaveats {
  fvg_health_no_history: boolean
  rsidir: OverlayProvenance
  trcdir: OverlayProvenance
  trc_reconstruction_note: string | null
  contract_note: string | null
}

export interface AssessmentReport {
  generated_at: string
  at: string | null
  is_historical: boolean
  caveats: HistoricalCaveats | null
  instruments: InstrumentAssessment[]
}
