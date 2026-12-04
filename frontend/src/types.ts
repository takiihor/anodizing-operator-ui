export type Mode = 'automatic' | 'manual'
export type Quality = 'live' | 'stale' | 'unavailable'

export type AgvAction = 'connect' | 'disconnect' | 'arm' | 'disarm' | 'query_status' | 'stop'
  | 'forward' | 'reverse' | 'rotate_clockwise' | 'rotate_counterclockwise'

export interface AgvAuthority {
  controller: string
  connectionId: number
  stopGeneration: number
}

export interface AgvStatus {
  setupUrl: string | null
  linkMode?: 'simulator' | 'serial' | 'wired'
  canConnect?: boolean
  canDisconnect?: boolean
  authority: AgvAuthority
  sequence: number
  connected: boolean
  transport: 'serial' | 'simulator' | 'wired' | null
  armed: boolean
  fresh: boolean
  motion: 'moving' | 'stopped' | 'unknown'
  speed: number | null
  fault: number | null
  statusAge: number | null
  motionBlock: string | null
  error: string | null
  canStop: boolean
  canQuery: boolean
  haltPending: boolean
  results: Partial<Record<AgvAction, { id: number; state: string; acknowledged: boolean; confirmedStopped: boolean }>>
}

export interface GatewayAgvFeedback {
  connected: boolean
  fresh: boolean
  statusAge: number | null
  station: number | null
  tank: number | null
  arrived: boolean
  targetStation: number | null
  targetTank: number | null
  motion: 'moving' | 'stopped' | 'unknown'
  speed: number | null
  fault: number | null
  signals: Partial<Record<string, number | boolean | string>>
}

export interface GatewayAgvStatus {
  linkMode: 'ipc-gateway'
  device: GatewayAgvFeedback | null
  stop?: { id: string; confirmed: boolean }
}

export type JobGatewayStatus = { configured: false } | {
  configured: true
  health: { build: string; protocol: number; enabled: boolean; simulated: boolean; motionEnabled: boolean }
  status: { owner: string | null; armed: boolean; activeJobId: string | null; recoveryRequired: boolean }
  agv: GatewayAgvFeedback | null
  jobs: { job_id?: string; type?: string; state?: string }[]
}

export interface MockStationVisit {
  tanks: number[]
  busy: boolean
  job: {
    jobId: string
    tank: number
    station: number
    state: 'claiming' | 'waiting_for_arm' | 'submitting' | 'checking' | 'accepted' | 'running'
      | 'done' | 'stopped' | 'cancelled' | 'refused' | 'failed' | 'unknown'
    message: string | null
    arm?: { owner: string; remainingSeconds: number }
  } | null
}

export interface Field {
  key: string
  label: string
  unit: string
  /** Allowed range set in Settings (within the PLC limits). */
  min: number
  max: number
  /** Hard limits from the PLC catalog. */
  plcMin: number
  plcMax: number
  /** Whether operators can change this setting in Manual. */
  editable: boolean
  step: number
  tag: string
  value: number | null
}

export interface TankFieldSetup {
  editable: boolean
  min: number
  max: number
}

export interface TankSetupBody {
  name: string
  fields: Record<string, TankFieldSetup>
}

export interface RecipeLibrary {
  recipes: Recipe[]
  selected: string
}

export type Page = 'run' | 'manual' | 'recipes' | 'settings' | 'agv'

export type TankControlId = 'cycle' | 'filter' | 'heater' | 'ultrasonic' | 'door' | 'swing' | 'rectifier' | 'pressure'
export type DoorPilotAction = 'open' | 'close' | 'clear' | 'resolve'

export interface TankControl {
  id: TankControlId
  label: string
  active: boolean | null
}

export interface Tank {
  id: number
  name: string
  temperature: number | null
  timer: number | null
  timerDone: boolean | null
  doorPosition?: 'Open' | 'Closed' | 'Between limits' | 'Conflicting feedback' | 'Unavailable' | null
  doorSignals?: {
    tagTank: number
    opened: boolean | null
    closed: boolean | null
    openCommand: boolean | null
    closeCommand: boolean | null
  } | null
  alarm: string | null
  alarmKnown: boolean
  details: { label: string; value: string }[]
  fields: Field[]
  controls: TankControl[]
}

export interface RecipeStep {
  tank: number
  temperature: number | null
  dwell: number
  plcTime: number
}

export interface DryRunStop {
  tank: number
  waitSeconds: number
}

export type RecipeKind = 'process' | 'dry-run'

export interface RecipeSummary {
  id: string
  name: string
  kind?: RecipeKind
}

interface SavedRecipe extends RecipeSummary {
  revision: number
  part: string
  date: string
}

export interface ProcessRecipe extends SavedRecipe {
  kind?: 'process'
  steps: RecipeStep[]
}

export interface DryRunRecipe extends SavedRecipe {
  kind: 'dry-run'
  repeatCount: number
  steps: DryRunStop[]
}

export type Recipe = ProcessRecipe | DryRunRecipe

export interface DryRunStatus {
  recipeId: string
  revision: number
  state: 'running' | 'complete' | 'stopped' | 'refused' | 'failed' | 'unknown'
  passNumber: number
  step: number
  job: MockStationVisit['job']
  waitRemainingSeconds: number | null
}

/** A test run of the selected recipe on the live console's private simulator. */
export interface RecipeTestStatus {
  recipe: { id: string; revision: number; name: string } | null
  startPosition?: number
  estimate?: { processSeconds: number; travelSeconds: number }
  run: LineStatus['run'] | null
  agv?: LineStatus['agv']
  simulatedTravel?: SimulatedTravel | null
  timers?: Record<number, { timer: number | null; timerDone: boolean | null }>
}

export interface SimulatedTravel {
  durationMs: number
  remainingMs: number
  turnDurationMs: number
  turns: { corner: 'lower' | 'upper'; degrees: 90 | -90 }[]
}

export type ManualProductionAction = 'locate-pick' | 'locate-place' | 'pick' | 'place'
export interface ProductionStatus {
  supported: boolean
  fresh: boolean
  busy: boolean
  revision: string | null
  station: number | null
  actions: Record<ManualProductionAction | 'start', string | null>
  robot: {
    connected: boolean | null; state: string | null; fault: string | null
    gripper: string | null; bar: string | null; travelPose: boolean | null
  } | null
  operation: {
    request_id: string | null; job_id: string | null; type: string | null; state: string
    phase: string | null; cycle: string | null; reason: string | null
    recipe_id: string | null; recipe_name: string | null; recipe_revision: number | null
    station: number | null; step: number | null; total_steps: number | null
  } | null
}

export interface LineStatus {
  mode: Mode | null
  simulation: boolean
  plc: { quality: Quality; sampleTime: string | null; remote: boolean | null }
  production?: ProductionStatus
  doorPilot?: { tank: number; revision: string | null; nextAction: DoorPilotAction | null; message: string }
  jobGatewayMode?: 'read' | 'mock' | 'supervised'
  agvSource?: 'ipc-gateway'
  agvTankStations?: Partial<Record<number, number>>
  agv: { station: number | null; stationConfirmed: boolean; destination: number | null; moving: boolean }
  manualTravel?: { durationMs: number; remainingMs: number } | null
  simulatedTravel?: SimulatedTravel | null
  stationVisit?: MockStationVisit
  dryRun?: DryRunStatus | null
  mockStationVisit?: MockStationVisit
  stationVisitTest?: MockStationVisit
  recipeTest?: RecipeTestStatus
  scenario: { lowWater: boolean; timeScale: number } | null
  run: {
    state: 'idle' | 'running' | 'stopped' | 'complete'
    step: number | null
    nextTank: number | null
    phase: 'travel' | 'dwell' | null
    blockers: string[]
  }
  tanks: Tank[]
  recipe: Recipe
  recipes: RecipeSummary[]
  recipeKinds?: RecipeKind[]
  recipeStepLimit: number
}

export type Command =
  | { action: 'mode'; mode: Mode }
  | { action: 'settings'; tank: number; values: Record<string, number> }
  | { action: 'tank-control'; tank: number; control: TankControlId; active: boolean }
  | { action: 'plc-door'; tank: number; operation: DoorPilotAction; revision: string; confirmed: true }
  | { action: 'move'; tank: number }
  | { action: 'station-visit'; tank: number; confirmed: true }
  | { action: 'test-station-visit' }
  | { action: 'recipe-test'; operation: 'start'; recipeId: string; revision: number; agvStart: number | null }
  | { action: 'recipe-test'; operation: 'stop' }
  | { action: 'dry-run'; recipeId: string; revision: number; confirmed: true }
  | ({ action: 'production'; revision: string; requestId: string } & (
      { operation: 'start'; recipeId: string; recipeRevision: number }
      | { operation: ManualProductionAction; tank: number }
    ))
  | { action: 'simulation'; lowWater: boolean; quality: Quality }
  | { action: 'select-recipe'; id: string }
  | ({ action: 'save-recipe'; id: string | null; revision: number | null; name: string; part: string } & (
      { kind?: 'process'; steps: RecipeStep[] }
      | { kind: 'dry-run'; repeatCount: number; steps: DryRunStop[] }
    ))
  | { action: 'delete-recipe'; id: string; revision: number }
  | { action: 'tank-setup'; tank: number; setup: TankSetupBody }
  | { action: 'tank-setup-default'; tank: number }
  | { action: 'start'; recipeId: string; revision: number }
  | { action: 'stop' | 'reset' }
