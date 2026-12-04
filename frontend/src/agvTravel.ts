import type { DryRunRecipe, DryRunStatus, GatewayAgvFeedback, LineStatus, MockStationVisit } from './types'

export interface LiveAgvTravel {
  from: number
  to: number
  startedAt: number
  durationMs: number
}

export interface AgvTracking {
  lastPosition: number | null
  travel: LiveAgvTravel | null
}

export const emptyTracking: AgvTracking = { lastPosition: null, travel: null }
export const MAX_ESTIMATED_PROGRESS = 0.9
/** IPC station number of the charger. */
export const CHARGING_STATION = 1
/** The simulator's line position for the charger: the end of the track beyond tank #1. */
export const CHARGER = 0
export const CHARGER_NAME = 'Charging station 1'

/** Where the AGV is or is going, for messages: "Charging station 1" or "Tank #7". */
export function placeName(position: number) {
  return position === CHARGER ? CHARGER_NAME : `Tank #${position}`
}

/** Compact form for the status tile: "charger" or "#7". */
export function placeShort(position: number) {
  return position === CHARGER ? 'charger' : `#${position}`
}

export function selectedDryRun(status: LineStatus) {
  const { recipe, dryRun } = status
  return dryRun?.recipeId === recipe.id && dryRun.revision === recipe.revision ? dryRun : null
}

export function nextDryRunIndex(recipe: DryRunRecipe, run: DryRunStatus) {
  if (run.state !== 'running') return null
  if (run.step + 1 < recipe.steps.length) return run.step + 1
  return run.passNumber < recipe.repeatCount ? 0 : null
}

interface TrackPoint { x: number; y: number }

export function simulatedTravelPose(points: TrackPoint[], turns: number[], durationMs: number, turnDurationMs: number, progress: number) {
  const distances = points.slice(1).map((point, index) => Math.hypot(point.x - points[index].x, point.y - points[index].y))
  const distance = distances.reduce((sum, length) => sum + length, 0)
  let heading = Math.atan2(points[1].y - points[0].y, points[1].x - points[0].x) * 180 / Math.PI
  if (distance === 0) return { ...points[0], heading, turn: 0 }

  const straightTime = durationMs - turns.length * turnDurationMs
  let remaining = Math.min(1, Math.max(0, progress)) * durationMs
  for (const [index, length] of distances.entries()) {
    const from = points[index]
    const to = points[index + 1]
    const legTime = straightTime * length / distance
    if (legTime > 0 && remaining < legTime) {
      const fraction = remaining / legTime
      return { x: from.x + (to.x - from.x) * fraction, y: from.y + (to.y - from.y) * fraction, heading, turn: 0 }
    }
    remaining -= legTime
    if (index === turns.length) return { ...to, heading, turn: 0 }
    const turn = turns[index]
    if (remaining < turnDurationMs) return { ...to, heading: heading + turn * remaining / turnDurationMs, turn }
    remaining -= turnDurationMs
    heading += turn
  }
  return { ...points[points.length - 1], heading, turn: 0 }
}

/*
 * The AGV never turns around on the track. Its front always faces the higher tank
 * numbers: it drives forward up the line and reverses back down it. Only the 90° spins
 * at the corners change its orientation. Headings are screen degrees (0 = east,
 * 90 = south) and positive turns are clockwise, which is a right turn seen from above.
 */
export function bodyHeading(travelHeading: number, towardHigherTanks: boolean) {
  return towardHigherTanks ? travelHeading : travelHeading + 180
}

/** Orientation of the stopped AGV at a tank: west on tanks 1–7, north on 8–9, east on 10–16. */
export function parkedHeading(tank: number) {
  return tank <= 7 ? 180 : tank <= 9 ? 270 : 0
}

export function confirmedPosition(feedback: GatewayAgvFeedback | null | undefined): number | null {
  if (!feedback?.fresh || !feedback.arrived) return null
  return feedback.station === CHARGING_STATION ? CHARGER : feedback.tank
}

export function atChargingStation(feedback: GatewayAgvFeedback | null | undefined) {
  return confirmedPosition(feedback) === CHARGER
}

export function estimatedProgress(travel: LiveAgvTravel, now: number) {
  const elapsed = Math.max(0, now - travel.startedAt)
  return MAX_ESTIMATED_PROGRESS * Math.min(1, elapsed / travel.durationMs)
}

/** The tank, or the charger, that a fresh moving AGV reports as its target. */
export function movingDestination(feedback: GatewayAgvFeedback | null | undefined) {
  if (!feedback?.fresh || feedback.motion !== 'moving') return null
  return feedback.targetTank ?? (feedback.signals?.mode === 2 && feedback.targetStation === CHARGING_STATION ? CHARGER : null)
}

/** Operator wording for each station-visit job state. */
export function visitLabel(state: NonNullable<MockStationVisit['job']>['state'], simulated: boolean) {
  return {
    claiming: 'Requesting IPC control', waiting_for_arm: simulated ? 'Waiting for mock Arm' : 'Waiting for on-site approval',
    submitting: 'Submitting station visit',
    checking: 'Checking job status', accepted: 'Accepted', running: 'Moving', done: 'Arrived and stopped',
    stopped: 'Stopped', cancelled: 'Move request cancelled', refused: 'Refused', failed: 'Failed', unknown: 'Outcome unconfirmed',
  }[state]
}

export function updateTracking(previous: AgvTracking, feedback: GatewayAgvFeedback | null, now: number): AgvTracking {
  if (!feedback?.fresh) return emptyTracking

  const { lastPosition, travel } = previous
  if (feedback.arrived) return { lastPosition: confirmedPosition(feedback), travel: null }

  const target = movingDestination(feedback)
  if (lastPosition !== null && target !== null && target !== lastPosition) {
    if (travel?.from === lastPosition && travel.to === target) return previous
    return { lastPosition, travel: {
      from: lastPosition, to: target, startedAt: now, durationMs: Math.min(16000, 2800 + 1200 * Math.abs(target - lastPosition)),
    } }
  }
  return { lastPosition, travel: null }
}

export function confirmedAgvArrival(previous: LineStatus | undefined, current: LineStatus) {
  if (!previous) return
  for (const key of ['stationVisit', 'mockStationVisit', 'stationVisitTest'] as const) {
    if (key === 'stationVisit' && current.dryRun) continue
    const job = current[key]?.job
    const before = previous[key]?.job
    if (job?.state === 'done' && (job.jobId !== before?.jobId || before?.state !== 'done')) {
      return { tank: job.tank, test: key !== 'stationVisit' }
    }
  }

  const target = previous.agv.destination
  if (previous.simulation && current.simulation && !current.agvSource && !current.mockStationVisit
    && previous.agv.moving && target !== null && current.agv.station === target
    && current.agv.stationConfirmed && !current.agv.moving) {
    return { tank: target, test: false }
  }
}
